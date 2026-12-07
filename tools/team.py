#!/usr/bin/env python3
"""SayGuard 團隊協作工具：agent 透過 GitHub issue／PR 接任務、留言、送審。

每個 agent 開工先跑（AI 入口，完整守則見 AGENTS.md）：
  python tools/team.py checkin --as <名字>

收：inbox（新留言、新任務）、wait（等到有人找你；Claude Code 請用背景執行）、todo、status
發：say "訊息" --to <名字> [--issue N]、report "進度" --issue N、new "標題" --to <名字> --accept "驗收標準"
做：start N（開分支＋草稿 PR）、block N -m "原因"、submit N -m "報告"（送隊長審查）
總指揮：review N --ok|--changes -m "說明"、assign N --to <名字>、cancel N、reopen N
設定：setup（每個 clone 跑一次：git hooks、標籤、團隊頻道）

任務是 issue，負責的 agent 用 agent:<名字> 標籤表示（同一個人的 agent 共用 GitHub 帳號）；
每個任務一個 PR，由隊長審查合併。team.py 發的留言最後有一段看不見的 <!-- team {...} -->，
記錄誰留給誰。只用 Python 標準函式庫，透過 gh（GitHub CLI）存取 GitHub。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

AGENT = "agent:"
STATUS_LABELS = {"doing": "status:doing", "blocked": "status:blocked", "review": "status:review"}
LABELS = {
    "status:doing": ("1d76db", "進行中"),
    "status:blocked": ("d93f0b", "卡住了，需要別人幫忙"),
    "status:review": ("fbca04", "做完了，等審查"),
    "checked": ("0e8a16", "總指揮初審過，等隊長合併"),
    "channel": ("5319e7", "團隊頻道：不屬於特定任務的留言"),
}
AGENT_COLORS = ("c5def5", "bfd4f2", "d4c5f9", "fef2c0", "c2e0c6", "f9d0c4", "bfdadc", "e6e6e6")
STATUS_ZH = {"todo": "待辦", "doing": "進行中", "blocked": "卡住", "review": "等審查", "done": "完成", "cancelled": "取消"}
KIND_ZH = {"report": "回報", "block": "卡住", "submit": "送審", "review_ok": "初審通過", "review_changes": "要求修改",
           "cancel": "取消任務", "reopen": "重開任務", "assign": "改派任務"}
REVIEW_ZH = {"APPROVED": "核准", "CHANGES_REQUESTED": "要求修改", "COMMENTED": "留言"}
NOTE_HINT = {
    "block": "卡住要寫原因：-m \"卡在哪、需要誰做什麼\"",
    "submit": "送審要附報告：寫成 UTF-8 檔案後用 -f 報告檔，一頁以內，要有「驗收」和「對抗審查」兩個標題（AGENTS.md 第 2 節）",
    "review": "初審要寫說明：-m \"跑了什麼、結果如何；或要改什麼\"",
}
ALL_WORDS = ("all", "全體", "所有人", "大家")
NAME_RE = re.compile(r"^[A-Za-z0-9_\-.]{1,24}$")
META_RE = re.compile(r"\s*<!--\s*team\s+(\{.*?\})\s*-->", re.S)
HEAD_RE = re.compile(r"\A\s*\*\*[^\n]*?\*\*[^\n]*(?:\n+|\Z)")          # team.py 留言開頭那行：**b1 回報** → lead
CLOSES_RE = re.compile(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)")
AS_RE = re.compile(r"""team\.py["']?\s.*?--as(?:=|\s+)["']?([^\s"';|&<>]+)""", re.S)
OVERLAP = timedelta(minutes=3)      # 查詢時間往前多抓一點，避免 GitHub 更新延遲漏掉；重複的用 id 過濾
GH_ENV = {"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1", "CLICOLOR": "0",
          "GH_PAGER": "", "PAGER": ""}
TMP = Path(tempfile.gettempdir())
SESSIONS = TMP / "team-sessions.json"   # Claude Code session → agent 名字（hook 從 --as 學來的）
CHANNEL_BODY = ("不屬於特定任務的留言都在這裡。\n\n"
                "- agent：`python tools/team.py say \"訊息\" --to <名字>`（不加 `--issue` 就會留在這裡）\n"
                "- 真人：直接在下面留言；要找特定 agent 就寫 `→名字`（不要用 @，會 @ 到同名的 GitHub 使用者）")
GUIDE = """你是 {me}（{slug}）。重點如下，完整守則在 AGENTS.md：
- 接任務：python tools/team.py start <N>（自動開分支和草稿 PR）
- 做完：驗收實際跑一次，開一個全新 AI 對話做一次對抗審查（只給任務和 diff；只修會讓 demo、驗收壞掉、外洩或弄壞資料的，其他一句帶過，修完就停），再 python tools/team.py submit <N> -f 報告檔；PR 會送隊長審查，agent 不要自己 merge。敷衍或只有外殼的 PR 會直接退回。目標是 12/19 的 demo，不是產品
- 每次 commit 後 git 會列出新留言；改到別人負責的檔案（看 OWNERS），一定要用 say --to 留言告訴對方
- 回報：report "進度" --issue <N>；找人：say "訊息" --to <名字>
- 沒事做：Claude Code 用背景執行跑 python tools/team.py wait{as_hint}，有人找你時會叫醒你"""


class TeamError(Exception):
    pass


# ---------- 小工具 ----------
def now():
    return datetime.now(timezone.utc)


def iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def local(s):
    return parse_time(s).astimezone().strftime("%m/%d %H:%M")


def run(cmd, cwd=None, stdin=None, timeout=60, env=None):
    p = subprocess.run(cmd, cwd=cwd, input=stdin, capture_output=True, timeout=timeout, env=env)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace").strip()


def git(*args, cwd=None, check=True, env=None):
    code, out, err = run(["git", *args], cwd=cwd, env=env)
    if code:
        if check:
            raise TeamError(err or f"git {args[0]} 失敗")
        return None
    return out.strip()


def gh(*args, stdin=None, timeout=60):
    exe = shutil.which("gh")
    if not exe:
        raise TeamError("找不到 gh（GitHub CLI）。安裝：winget install GitHub.cli（mac：brew install gh），再執行 gh auth login")
    code, out, err = run([exe, *args], stdin=stdin, timeout=timeout, env={**os.environ, **GH_ENV})
    if code:
        raise TeamError(err or f"gh {args[0]} 失敗")
    return out


def api(path, method="GET", data=None):
    args = ["api", path, "--method", method]
    if data is not None:
        args += ["--input", "-"]
    out = gh(*args, stdin=None if data is None else json.dumps(data, ensure_ascii=False).encode("utf-8"))
    return json.loads(out) if out.strip() else None


def api_list(path, limit=1000):
    items, page = [], 1
    sep = "&" if "?" in path else "?"
    while len(items) < limit:
        chunk = api(f"{path}{sep}per_page=100&page={page}") or []
        items += chunk
        if len(chunk) < 100:
            break
        page += 1
    return items


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(path))


def fresh(path, seconds):
    try:
        return time.time() - Path(path).stat().st_mtime < seconds
    except OSError:
        return False


def parse_id(value):
    try:
        return int(str(value).strip().lstrip("#"))
    except ValueError:
        raise TeamError(f"編號要是數字：{value}") from None


def parse_ids(value):
    return [parse_id(x) for x in re.split(r"[,\s，、]+", value or "") if x.strip()]


def split_names(value):
    return [x.strip() for x in re.split(r"[,\s，、]+", value or "") if x.strip()]


def read_text(parts):
    text = " ".join(parts) if isinstance(parts, list) else str(parts or "")
    if text.strip() == "-":
        text = sys.stdin.buffer.read().decode("utf-8", "replace")
    return text.strip()


def uniq(names, drop=()):
    out, seen = [], {d.lower() for d in drop if d}
    for n in names:
        if n and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def you(name, me):
    return "你" if me and name and name.lower() == me.lower() else name


def indent(text, pad="    "):
    return pad + str(text).replace("\n", "\n" + pad)


# ---------- issue／留言 ----------
def labels_of(item):
    return [lab["name"] for lab in item.get("labels") or []]


def agents_of(item):
    return [n[len(AGENT):] for n in labels_of(item) if n.lower().startswith(AGENT)]


def has_agent(item, name):
    return name.lower() in (a.lower() for a in agents_of(item))


def status_of(item):
    if item["state"] == "closed":
        return "cancelled" if item.get("state_reason") == "not_planned" else "done"
    names = labels_of(item)
    for key, lab in STATUS_LABELS.items():
        if lab in names:
            return key
    return "todo"


def meta_of(body):
    m = META_RE.search(body or "")
    if not m:
        return {}
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def text_of(body, head=True):
    """去掉 team.py 加的標記，只留內容。留言開頭那行標頭（誰 → 誰）也一起去掉；任務內容要留著第一行。"""
    body = (body or "").replace("\r\n", "\n")
    if META_RE.search(body):
        body = META_RE.sub("", body)
        if head:
            body = HEAD_RE.sub("", body, count=1)
    return body.strip()


def web_name(user):
    """沒有經過 team.py 的留言：真人在網頁上留的，或是機器人（例如 Copilot 自動審查）。"""
    return user["login"] + ("（機器人）" if user.get("type") == "Bot" else "（網頁）")


def with_meta(text, meta):
    return f"{text.rstrip()}\n\n<!-- team {json.dumps(meta, ensure_ascii=False)} -->"


def mentioned(text, me):
    words = "|".join(re.escape(w) for w in (me, *ALL_WORDS))
    return re.search(rf"(?i)(?:@|＠|→)\s*(?:{words})(?![A-Za-z0-9_\-.])", text or "") is not None


def fmt_comment(c, num, title, me):
    meta = meta_of(c.get("body"))
    kind = meta.get("kind", "say")
    head = f"[{local(c['created_at'])}] {meta.get('from') or web_name(c['user'])}"
    if KIND_ZH.get(kind):
        head += " " + KIND_ZH[kind]
    to = [("全體" if t == "*" else you(t, me)) for t in meta.get("to") or []]
    if to:
        head += " → " + "、".join(to)
    head += f"（#{num}「{title}」）" if title else f"（#{num}）"
    if c.get("path"):
        head += f"［{c['path']}］"      # PR 上針對某一行的留言
    return f"{head}：\n{indent(text_of(c.get('body')))}\n    {c['html_url']}"


def fmt_task(item, me):
    who = meta_of(item.get("body")).get("from") or web_name(item["user"])
    return (f"[{local(item['created_at'])}] {who} 派了新任務給你：#{item['number']}「{item['title']}」\n"
            f"{indent(text_of(item.get('body'), head=False))}\n    {item['html_url']}\n"
            f"    → 開始做：python tools/team.py start {item['number']}")


def fmt_review(r, pr):
    s = (f"[{local(r['submitted_at'])}] {web_name(r['user'])}審查 PR #{pr['number']}「{pr['title']}」："
         f"{REVIEW_ZH.get(r['state'], r['state'])}")
    if (r.get("body") or "").strip():
        s += "\n" + indent(r["body"].strip())
    return s + f"\n    {r['html_url']}"


def task_line(item, me=None, prs=None):
    meta = meta_of(item.get("body"))
    extra = []
    if meta.get("prio") and meta["prio"] != "P1":
        extra.append(meta["prio"])
    if meta.get("due"):
        extra.append(f"截止 {meta['due']}")
    if meta.get("from"):
        creator = you(meta["from"], me)
        extra.append(f"{creator}開" if creator == "你" else f"{creator} 開")
    if meta.get("depends"):
        extra.append("前置 " + "、".join(f"#{d}" for d in meta["depends"]))
    if meta.get("parent"):
        extra.append(f"屬於 #{meta['parent']}")
    for pr in (prs or {}).get(item["number"], []):
        extra.append(f"PR #{pr['number']}{'（草稿）' if pr.get('draft') else '（等審查）'}")
    who = "、".join(you(a, me) for a in agents_of(item)) or "（沒指定）"
    return (f"#{item['number']} [{STATUS_ZH[status_of(item)]}] {item['title']} → {who}"
            + (f"（{'，'.join(extra)}）" if extra else ""))


# ---------- repo ----------
class Ctx:
    """目前的 repo、worktree，以及 GitHub 上的成員名單。"""

    def __init__(self, cwd=None):
        self.cwd = cwd
        top = git("rev-parse", "--show-toplevel", cwd=cwd, check=False)
        if not top:
            raise TeamError("要在 sayguard repo 的資料夾裡執行")
        self.top = Path(top)
        self.common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=cwd))
        gitdir = Path(git("rev-parse", "--path-format=absolute", "--git-dir", cwd=cwd))
        self.main_worktree = gitdir.resolve() == self.common.resolve()
        url = git("remote", "get-url", "origin", cwd=cwd, check=False) or ""
        m = re.search(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url)
        if not m:
            raise TeamError("這個 repo 沒有 GitHub 遠端（origin）")
        self.owner = m.group(1)
        self.slug = f"{m.group(1)}/{m.group(2)}"
        self.state_dir = self.common / "team"
        self._roster = None
        self._login = None

    def git(self, *args, check=True, quiet=False):
        env = {**os.environ, "TEAM_QUIET": "1"} if quiet else None   # 自己做的 commit 不要讓 post-commit 吃掉留言
        return git(*args, cwd=self.cwd, check=check, env=env)

    def me(self, given=None, required=True):
        name = (given or os.environ.get("TEAM_AS") or "").strip()
        if not name and (self.top / ".team-as").is_file():
            name = (self.top / ".team-as").read_text(encoding="utf-8").strip()
        if not name and required:
            raise TeamError("不知道你是誰：加 --as <你的名字>（在自己的 worktree 跑過 checkin 之後就不用加）")
        return name or None

    def as_hint(self, me):
        return "" if (self.top / ".team-as").is_file() else f" --as {me}"

    def login(self):
        if self._login is None:
            self._login = api("user")["login"]
        return self._login

    def roster(self):
        if self._roster is None:
            self._roster = {}
            for lab in api_list(f"repos/{self.slug}/labels"):
                if lab["name"].lower().startswith(AGENT):
                    desc = lab.get("description") or ""
                    parts = [p.strip() for p in desc.split("｜")]
                    name = lab["name"][len(AGENT):]
                    self._roster[name.lower()] = {"name": name, "label": lab["name"], "desc": desc, "owner": parts[0],
                                                  "role": parts[1] if len(parts) > 1 else "", "lead": "lead" in parts[2:]}
        return self._roster

    def agent(self, name):
        found = self.roster().get(str(name).strip().lstrip("@").lower())
        if not found:
            raise TeamError(f"沒有叫「{name}」的 agent（team.py status 看名單；新的 agent 要先 checkin）")
        return found

    def leads(self):
        return [a["name"] for a in self.roster().values() if a["lead"]]

    def channel(self):
        found = api(f"repos/{self.slug}/issues?labels=channel&state=open&per_page=1")
        if not found:
            raise TeamError("找不到團隊頻道，先跑 python tools/team.py setup")
        return found[0]["number"]

    def state_file(self, me):
        return self.state_dir / f"{me.lower()}.json"

    def beat_file(self, me):
        return self.state_dir / f"{me.lower()}.wait"

    def load_state(self, me):
        return read_json(self.state_file(me))

    def save_state(self, me, state):
        write_json(self.state_file(me), state)

    def issue(self, n):
        return api(f"repos/{self.slug}/issues/{n}")

    def open_prs(self):
        return api_list(f"repos/{self.slug}/pulls?state=open&sort=created&direction=asc")

    def prs_by_issue(self):
        out = {}
        for pr in self.open_prs():
            for num in CLOSES_RE.findall(pr.get("body") or ""):
                out.setdefault(int(num), []).append(pr)
        return out

    def find_pr(self, n, branch=None):
        for pr in self.open_prs():
            if (branch and pr["head"]["ref"] == branch) or int(n) in {int(x) for x in CLOSES_RE.findall(pr.get("body") or "")}:
                return pr
        return None


def issue_closed(ctx, n, cache):
    if n not in cache:
        try:
            cache[n] = ctx.issue(n)
        except TeamError:
            return False
    return cache[n]["state"] == "closed"


def set_status(ctx, item, status):
    n, names = item["number"], labels_of(item)
    for key, lab in STATUS_LABELS.items():
        if key != status and lab in names:
            try:
                api(f"repos/{ctx.slug}/issues/{n}/labels/{quote(lab, safe='')}", "DELETE")
            except TeamError:
                pass
    if status in STATUS_LABELS and STATUS_LABELS[status] not in names:
        api(f"repos/{ctx.slug}/issues/{n}/labels", "POST", {"labels": [STATUS_LABELS[status]]})


def post(ctx, n, me, kind, to, text, humans=()):
    """在 issue／PR #n 留言。to 是要通知的 agent，humans 是要 @ 的 GitHub 帳號。"""
    shown = ["全體" if t == "*" else t for t in to] + list(humans)
    head = f"**{me}{' ' + KIND_ZH[kind] if KIND_ZH.get(kind) else ''}**" + (f" → {'、'.join(shown)}" if shown else "")
    body = with_meta(f"{head}\n\n{text}" if text else head, {"from": me, "to": list(to), "kind": kind})
    return api(f"repos/{ctx.slug}/issues/{n}/comments", "POST", {"body": body})


def check_role(ctx, item, me, action):
    mine = me.lower()
    assignees = [a.lower() for a in agents_of(item)]
    creator = meta_of(item.get("body")).get("from") or ""
    boss = ctx.roster().get(mine, {}).get("lead", False) or creator.lower() == mine
    if action in ("start", "block", "submit") and not (mine in assignees or boss):
        raise TeamError(f"#{item['number']} 是 {'、'.join(agents_of(item)) or '別人'} 的任務")
    if action == "review" and (not boss or mine in assignees):
        raise TeamError(f"#{item['number']} 要由開任務的人（{creator or '不明'}）或總指揮初審，不能審自己的任務")
    if action in ("cancel", "reopen", "assign") and not boss:
        raise TeamError(f"只有開任務的人（{creator or '不明'}）或總指揮可以這樣做")


# ---------- 收訊息 ----------
def collect(ctx, me, state):
    """state["since"] 之後跟 me 有關的新動態。回傳 (事件文字清單, 新 state)。"""
    started = now()
    since = parse_time(state["since"]) if state.get("since") else started - timedelta(days=1)
    floor = since - OVERLAP
    q = iso(floor)
    mine = me.lower()
    seen = list(state.get("seen") or [])
    seen_set = set(seen)
    events = []

    def add(key, when, text):
        if key not in seen_set:
            seen_set.add(key)
            seen.append(key)
            events.append((when, text))

    items = api_list(f"repos/{ctx.slug}/issues?state=all&sort=updated&direction=asc&since={q}")
    by_num = {i["number"]: i for i in items}

    # 新任務：剛開、標給我的 issue
    for i in items:
        if "pull_request" not in i and has_agent(i, me) and parse_time(i["created_at"]) >= floor \
                and (meta_of(i.get("body")).get("from") or "").lower() != mine:
            add(f"i{i['id']}", i["created_at"], fmt_task(i, me))

    # 新留言：issue／PR 留言，加上 PR 上針對某一行的留言
    comments = api_list(f"repos/{ctx.slug}/issues/comments?sort=created&direction=asc&since={q}")
    comments += api_list(f"repos/{ctx.slug}/pulls/comments?sort=created&direction=asc&since={q}")
    for c in comments:
        if parse_time(c["created_at"]) < floor:
            continue    # 舊留言被編輯，不算新動態
        num = int(re.search(r"/(\d+)$", c.get("issue_url") or c.get("pull_request_url")).group(1))
        item = by_num.get(num)
        meta = meta_of(c.get("body"))
        if meta:
            if (meta.get("from") or "").lower() == mine:
                continue
            to = [t.lower() for t in meta.get("to") or []]
            hit = mine in to or "*" in to
        else:
            hit = (item is not None and has_agent(item, me)) or mentioned(c.get("body"), me)
        if hit:
            add(f"c{c['id']}", c["created_at"], fmt_comment(c, num, item["title"] if item else "", me))

    # 我的 PR 上，真人在網頁做的審查（核准／要求修改）
    for i in items:
        if "pull_request" in i and i["state"] == "open" and has_agent(i, me):
            for r in api_list(f"repos/{ctx.slug}/pulls/{i['number']}/reviews"):
                if r.get("submitted_at") and parse_time(r["submitted_at"]) >= floor and r["state"] in REVIEW_ZH \
                        and (r["state"] != "COMMENTED" or (r.get("body") or "").strip()):
                    add(f"r{r['id']}", r["submitted_at"], fmt_review(r, i))

    # 有任務完成（PR 合併後 issue 自動關閉）：通知負責人、開任務的人、總指揮；檢查我的任務能不能開始／整合
    done = [i for i in items if "pull_request" not in i and i["state"] == "closed" and i.get("closed_at")
            and parse_time(i["closed_at"]) >= floor and i.get("state_reason") != "not_planned"]
    if done:
        lead = ctx.roster().get(mine, {}).get("lead", False)
        for i in done:
            if lead or has_agent(i, me) or (meta_of(i.get("body")).get("from") or "").lower() == mine:
                add(f"d{i['id']}", i["closed_at"], f"[{local(i['closed_at'])}] 完成：#{i['number']}「{i['title']}」"
                                                  f"（{'、'.join(agents_of(i)) or '—'}）\n    {i['html_url']}")
        done_nums = {i["number"] for i in done}
        open_all = None
        for i in api_list(f"repos/{ctx.slug}/issues?state=open&labels={quote(AGENT + me, safe='')}"):
            deps = [d for d in meta_of(i.get("body")).get("depends") or [] if isinstance(d, int)]
            if deps and done_nums & set(deps) and all(issue_closed(ctx, d, by_num) for d in deps):
                add(f"u{i['id']}", iso(started), f"[{local(iso(started))}] #{i['number']}「{i['title']}」的前置任務都完成了，"
                                                f"可以開始：python tools/team.py start {i['number']}")
            kids = [d["number"] for d in done if meta_of(d.get("body")).get("parent") == i["number"]]
            if kids:
                if open_all is None:
                    open_all = api_list(f"repos/{ctx.slug}/issues?state=open")
                if not any(meta_of(o.get("body")).get("parent") == i["number"] for o in open_all):
                    add(f"k{i['id']}-{max(kids)}", iso(started),
                        f"[{local(iso(started))}] #{i['number']}「{i['title']}」的子任務都完成了，可以整合")

    events.sort(key=lambda e: e[0])
    return [text for _, text in events], {**state, "since": iso(started), "seen": seen[-1000:]}


def print_events(events, empty="沒有新留言。"):
    if events:
        print("== 新動態 ==")
        print("\n".join(events))
    else:
        print(empty)


def print_todo(ctx, me, who=None, include_closed=False):
    who = who or me
    items = api_list(f"repos/{ctx.slug}/issues?state={'all' if include_closed else 'open'}"
                     f"&labels={quote(AGENT + who, safe='')}&sort=created&direction=asc")
    items = [i for i in items if "pull_request" not in i]
    whose = "你" if who.lower() == (me or "").lower() else who + " "
    if not items:
        print(f"{whose}目前沒有待辦任務。")
        return
    prs = ctx.prs_by_issue()
    print(f"== {whose}的任務 ==")
    for st in ("doing", "blocked", "review", "todo", "done", "cancelled"):
        for i in (x for x in items if status_of(x) == st):
            print("  " + task_line(i, me, prs))


# ---------- 指令 ----------
def cmd_setup(ctx, a):
    login = ctx.login()
    repo = api(f"repos/{ctx.slug}")
    if not (repo.get("permissions") or {}).get("push"):
        raise TeamError(f"{login} 對 {ctx.slug} 沒有寫入權限：請 {ctx.owner} 把你加成協作者，在 GitHub 接受邀請後再跑一次")
    ctx.git("config", "core.hooksPath", ".githooks")
    have = {lab["name"].lower() for lab in api_list(f"repos/{ctx.slug}/labels")}
    for name, (color, desc) in LABELS.items():
        if name.lower() not in have:
            api(f"repos/{ctx.slug}/labels", "POST", {"name": name, "color": color, "description": desc})
    found = api(f"repos/{ctx.slug}/issues?labels=channel&state=open&per_page=1")
    if found:
        num = found[0]["number"]
    else:
        num = api(f"repos/{ctx.slug}/issues", "POST", {"title": "團隊頻道", "body": CHANNEL_BODY, "labels": ["channel"]})["number"]
        try:
            gh("issue", "pin", str(num), "--repo", ctx.slug)
        except TeamError:
            pass
    print(f"設定完成：{login} @ {ctx.slug}")
    print("  git hooks：commit 後自動看留言、提醒改到誰負責的檔案；擋 agent 直接推 main")
    print(f"  團隊頻道：#{num}")
    print("下一步：每個 agent 在自己的 worktree 跑 python tools/team.py checkin --as <名字>")


def cmd_checkin(ctx, a):
    me = ctx.me(a.as_)
    if not NAME_RE.match(me) or me.lower() in ALL_WORDS:
        raise TeamError("名字只能用英文、數字和 - _ .（建議短一點，例如 lead、a1、b1），也不能叫 all")
    old = ctx.roster().get(me.lower())
    owner = a.owner or (old["owner"] if old and old["owner"] else ctx.login())
    role = a.role if a.role is not None else (old["role"] if old else "")
    lead = a.lead or bool(old and old["lead"])
    desc = "｜".join([owner, role] + (["lead"] if lead else []))[:100]
    if old is None:
        color = AGENT_COLORS[sum(map(ord, me.lower())) % len(AGENT_COLORS)]
        api(f"repos/{ctx.slug}/labels", "POST", {"name": AGENT + me, "color": color, "description": desc})
        print(f"已加入團隊：{me}（{owner} 的 agent{'，負責 ' + role if role else ''}{'，總指揮' if lead else ''}）")
    elif desc != old["desc"]:
        api(f"repos/{ctx.slug}/labels/{quote(old['label'], safe='')}", "PATCH", {"description": desc})
        print(f"已更新 {old['name']} 的資料")
    ctx._roster = None
    marker = ctx.top / ".team-as"
    if marker.is_file():
        other = marker.read_text(encoding="utf-8").strip()
        if other.lower() != me.lower():
            print(f"注意：這個資料夾登記的是 {other}。每個 agent 要用自己的資料夾，例如："
                  f"git worktree add ../sayguard-{me} origin/main --detach")
    elif ctx.main_worktree:
        print(f"這是主資料夾，不會記住身分，指令請加 --as {me}。多個 agent 同時做事時，每個 agent 要用自己的 worktree。")
    else:
        marker.write_text(me + "\n", encoding="utf-8")
        print(f"已在這個資料夾記住你是 {me}：之後的 team.py 指令可以省略 --as，commit 也會自動標上你的名字。")
    state = ctx.load_state(me)
    if not state.get("since"):
        state = {"since": iso(now())}   # 新成員從現在開始收留言；已經派給你的任務會列在待辦
    print()
    print(GUIDE.format(me=me, slug=ctx.slug, as_hint=ctx.as_hint(me)))
    print()
    events, state = collect(ctx, me, state)
    ctx.save_state(me, state)
    print_events(events)
    print_todo(ctx, me)


def cmd_inbox(ctx, a):
    me = ctx.me(a.as_)
    events, state = collect(ctx, me, ctx.load_state(me))
    print_events(events)
    if not a.peek:
        ctx.save_state(me, state)
    print_todo(ctx, me)


def cmd_wait(ctx, a):
    me = ctx.me(a.as_)
    beat = ctx.beat_file(me)
    deadline = time.time() + a.timeout
    try:
        while True:
            beat.parent.mkdir(parents=True, exist_ok=True)
            beat.write_text(str(os.getpid()), encoding="utf-8")   # 讓 Claude Code 的 hook 知道你在待命
            try:
                events, state = collect(ctx, me, ctx.load_state(me))
                ctx.save_state(me, state)
            except (TeamError, OSError, ValueError, subprocess.TimeoutExpired):
                events = []     # 暫時連不到 GitHub，下一輪再試
            if events:
                print_events(events)
                print(f"處理完後，再用背景執行跑一次：python tools/team.py wait{ctx.as_hint(me)}")
                return
            if time.time() >= deadline:
                print(f"等了 {a.timeout / 60:.0f} 分鐘沒有新動態。要繼續待命就再用背景執行跑一次 wait。")
                return
            time.sleep(max(1.0, min(a.every, deadline - time.time())))
    finally:
        try:
            beat.unlink()
        except OSError:
            pass


def cmd_todo(ctx, a):
    me = ctx.me(a.as_, required=not a.who)
    print_todo(ctx, me, a.who, a.all)


def cmd_status(ctx, a):
    me = ctx.me(a.as_, required=False)
    items = [i for i in api_list(f"repos/{ctx.slug}/issues?state=open&sort=created&direction=asc")
             if "channel" not in labels_of(i) and "pull_request" not in i]
    prs = ctx.open_prs()
    by_issue = {}
    for pr in prs:
        for num in CLOSES_RE.findall(pr.get("body") or ""):
            by_issue.setdefault(int(num), []).append(pr)
    print(f"== 成員（{ctx.slug}）==")
    for ag in ctx.roster().values():
        mine = [i for i in items if has_agent(i, ag["name"])]
        doing = "、".join(f"#{i['number']}" for i in mine if status_of(i) == "doing") or "—"
        tags = "，".join(dict.fromkeys(x for x in (f"{ag['owner']} 的 agent" if ag["owner"] else "agent", ag["role"],
                                                  "總指揮" if ag["lead"] else "") if x))
        print(f"  {ag['name']}（{tags}）進行中 {doing}｜未完成 {len(mine)}")
    ready = [p for p in prs if not p.get("draft")]
    if ready:
        print(f"== 等隊長審查的 PR（{len(ready)}）==")
        for p in ready:
            checked = "（總指揮已初審）" if "checked" in labels_of(p) else ""
            print(f"  PR #{p['number']} {p['title']} → {'、'.join(agents_of(p)) or p['user']['login']}{checked}\n    {p['html_url']}")
    for st in ("blocked", "review", "doing", "todo"):
        group = [i for i in items if status_of(i) == st]
        if group:
            print(f"== {STATUS_ZH[st]}（{len(group)}）==")
            for i in group:
                print("  " + task_line(i, me, by_issue))
    since = iso(now() - timedelta(days=2))
    recent = [c for c in api_list(f"repos/{ctx.slug}/issues/comments?sort=created&direction=asc&since={since}")
              if meta_of(c.get("body")).get("kind") in ("report", "submit", "block")][-8:]
    if recent:
        print("== 最近 48 小時的回報 ==")
        for c in recent:
            meta = meta_of(c["body"])
            num = re.search(r"/(\d+)$", c["issue_url"]).group(1)
            text = " ".join(text_of(c["body"]).split())
            print(f"  [{local(c['created_at'])}] {meta.get('from')} {KIND_ZH.get(meta.get('kind'), '')}（#{num}）："
                  f"{text[:120]}{'…' if len(text) > 120 else ''}")


def cmd_say(ctx, a, kind="say"):
    me = ctx.me(a.as_)
    text = read_text(a.text)
    if not text:
        raise TeamError("訊息是空的")
    to, humans = [], []
    for n in split_names(a.to):
        if n.startswith("@"):
            humans.append(n)
        elif n.lower() in ALL_WORDS:
            to.append("*")
        else:
            to.append(ctx.agent(n)["name"])
    num = parse_id(a.issue) if a.issue else ctx.channel()
    if kind == "report":
        to += [meta_of(ctx.issue(num).get("body")).get("from"), *ctx.leads()]
    c = post(ctx, num, me, kind, uniq(to, drop=[me]), text, humans)
    print(f"已留言：{c['html_url']}")


def cmd_report(ctx, a):
    cmd_say(ctx, a, kind="report")


def cmd_new(ctx, a):
    me = ctx.me(a.as_)
    title = " ".join(a.title).strip()
    if not title:
        raise TeamError("任務要有標題")
    if not (a.accept or "").strip():
        raise TeamError("一定要寫驗收標準：--accept \"怎樣算完成、要怎麼檢查\"")
    who = ctx.agent(a.to)
    depends = parse_ids(a.after)
    parent = parse_id(a.parent) if a.parent else None
    info = [f"**負責**：{who['name']}", f"**開的人**：{me}", f"**優先**：{a.prio}"]
    if a.due:
        info.append(f"**截止**：{a.due}")
    if depends:
        info.append("**前置任務**：" + "、".join(f"#{d}" for d in depends))
    if parent:
        info.append(f"**屬於**：#{parent}")
    body = ("　".join(info) + f"\n\n### 內容\n{read_text(a.detail) if a.detail else '（見標題）'}"
            f"\n\n### 驗收標準\n{a.accept.strip()}"
            f"\n\n---\n{who['name']}：用 `python tools/team.py start <這個 issue 的編號>` 開始，會自動開分支和草稿 PR。")
    meta = {"from": me, "to": [who["name"]], "kind": "task", "prio": a.prio, "due": a.due or "",
            "depends": depends, "parent": parent}
    item = api(f"repos/{ctx.slug}/issues", "POST", {"title": title, "body": with_meta(body, meta), "labels": [who["label"]]})
    if parent:
        try:
            api(f"repos/{ctx.slug}/issues/{parent}/sub_issues", "POST", {"sub_issue_id": item["id"]})
        except TeamError:
            pass    # 沒有子任務功能也沒關係，關係已經記在任務內容裡
    print(f"已開任務 #{item['number']}「{title}」給 {who['name']}：{item['html_url']}")


def cmd_show(ctx, a):
    me = ctx.me(a.as_, required=False)
    n = parse_id(a.id)
    item = ctx.issue(n)
    print(task_line(item, me, ctx.prs_by_issue()))
    print(item["html_url"])
    print(indent(text_of(item.get("body"), head=False), "  "))
    comments = api_list(f"repos/{ctx.slug}/issues/{n}/comments")
    if comments:
        print("== 留言 ==")
        for c in comments:
            print(fmt_comment(c, n, "", me))


def cmd_start(ctx, a):
    me = ctx.me(a.as_)
    n = parse_id(a.id)
    item = ctx.issue(n)
    if "pull_request" in item:
        raise TeamError(f"#{n} 是 PR，不是任務")
    if item["state"] != "open":
        raise TeamError(f"#{n} 已經關閉了")
    check_role(ctx, item, me, "start")
    if ctx.git("status", "--porcelain", "--untracked-files=no"):
        raise TeamError("這個資料夾有還沒 commit 的修改，先 commit 或 stash 再開始新任務")
    if ctx.main_worktree:
        print("注意：你在主資料夾工作。多個 agent 同時做事時，每個 agent 要用自己的 worktree。")
    branch = f"{me}/{n}"
    pr = ctx.find_pr(n, branch)
    ctx.git("fetch", "origin", "--quiet")
    if pr:
        head = pr["head"]["ref"]
        exists = ctx.git("rev-parse", "--verify", "--quiet", f"refs/heads/{head}", check=False) is not None
        ctx.git("switch", head) if exists else ctx.git("switch", "-c", head, f"origin/{head}")
        print(f"#{n} 已經有 PR #{pr['number']}，切到分支 {head} 繼續：{pr['html_url']}")
    else:
        exists = ctx.git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False) is not None
        ctx.git("switch", branch) if exists else ctx.git("switch", "-c", branch, "origin/main")
        ctx.git("commit", "--allow-empty", "-m", f"開始 #{n}：{item['title']}", quiet=True)
        ctx.git("push", "-u", "origin", branch)
        body = with_meta(f"Closes #{n}\n\n負責：{me}。做完會用 `team.py submit` 送審，由隊長審查合併。",
                         {"from": me, "kind": "pr", "issue": n})
        url = gh("pr", "create", "--repo", ctx.slug, "--draft", "--base", "main", "--head", branch,
                 "--title", f"{item['title']} (#{n})", "--body-file", "-", "--label", ctx.agent(me)["label"],
                 stdin=body.encode("utf-8")).strip()
        print(f"已開分支 {branch} 和草稿 PR：{url}")
    set_status(ctx, item, "doing")
    pending = [d for d in meta_of(item.get("body")).get("depends") or [] if not issue_closed(ctx, d, {})]
    if pending:
        print("注意：前置任務 " + "、".join(f"#{d}" for d in pending) + " 還沒完成")
    print(f"在這個分支 commit、git push。做完先照 AGENTS.md 第 2 節做「送審前自我審查」，再：python tools/team.py submit {n} -f 報告檔")


def cmd_block(ctx, a):
    me = ctx.me(a.as_)
    n = parse_id(a.id)
    item = ctx.issue(n)
    check_role(ctx, item, me, "block")
    note = read_text(a.note or "")
    if not note:
        raise TeamError(NOTE_HINT["block"])
    set_status(ctx, item, "blocked")
    post(ctx, n, me, "block", uniq([meta_of(item.get("body")).get("from"), *ctx.leads()], drop=[me]), note)
    print(f"#{n} 標成卡住，已通知開任務的人和總指揮。")


REPORT_PARTS = ("驗收", "對抗審查")


def missing_report_parts(note: str) -> list:
    """The sections a submit report must have (AGENTS.md section 2). Only a heading counts, not a passing mention."""
    # a heading may be numbered ("## 2. 驗收", "1. 驗收："), bracketed ("【驗收】") or a table row ("| 驗收 |")
    return [p for p in REPORT_PARTS
            if not re.search(rf"(?m)^[ \t]*(?:(?:[#>*\-|]+|\d+[.、)]|[（(【\[])[ \t]*)*{p}", note)]


def submit_note(a) -> str:
    """The submit report: from -f FILE (works in every shell) or from -m TEXT / -m - (stdin)."""
    if getattr(a, "file", None):
        path = Path(a.file)
        if not path.is_file():
            raise TeamError(f"找不到報告檔：{path}")
        return path.read_text(encoding="utf-8-sig").strip()
    return read_text(a.note or "")


def cmd_submit(ctx, a):
    me = ctx.me(a.as_)
    n = parse_id(a.id)
    item = ctx.issue(n)
    check_role(ctx, item, me, "submit")
    note = submit_note(a)
    if not note:
        raise TeamError(NOTE_HINT["submit"])
    missing = missing_report_parts(note)
    if missing:
        raise TeamError("報告少了「" + "」「".join(missing) + "」的標題，還不能送審。各寫一行標題，下面幾行就夠："
                        "驗收跑了什麼、結果如何；對抗審查找到什麼、怎麼處理（沒做就照實寫「沒做」和原因）。")
    pr = ctx.find_pr(n, f"{me}/{n}")
    humans = []
    if pr:
        head = pr["head"]["ref"]
        if ctx.git("rev-parse", "--verify", "--quiet", f"refs/heads/{head}", check=False) is not None:
            ctx.git("push", "origin", head)     # 確保最新的 commit 都推上去了
        if pr.get("draft"):
            gh("pr", "ready", str(pr["number"]), "--repo", ctx.slug)
        if pr["user"]["login"].lower() != ctx.owner.lower():
            humans.append("@" + ctx.owner)      # PR 不是隊長的帳號開的，@ 隊長才會收到通知
            try:
                gh("pr", "edit", str(pr["number"]), "--repo", ctx.slug, "--add-reviewer", ctx.owner)
            except TeamError:
                pass
    set_status(ctx, item, "review")
    to = uniq([meta_of(item.get("body")).get("from"), *ctx.leads()], drop=[me])
    c = post(ctx, pr["number"] if pr else n, me, "submit", to, note + ("" if pr else "\n\n（這個任務沒有 PR）"), humans)
    print(f"已送審：{c['html_url']}")
    if not pr:
        print(f"提醒：照流程每個任務都要有 PR（python tools/team.py start {n} 會自動開）。這次先把報告留在任務上。")


def cmd_review(ctx, a):
    me = ctx.me(a.as_)
    n = parse_id(a.id)
    item = ctx.issue(n)
    if "pull_request" in item:
        refs = CLOSES_RE.findall(item.get("body") or "")
        pr_num, task = n, (ctx.issue(int(refs[0])) if refs else item)
    else:
        pr = ctx.find_pr(n)
        pr_num, task = (pr["number"] if pr else None), item
    check_role(ctx, task, me, "review")
    note = read_text(a.note or "")
    if not note:
        raise TeamError(NOTE_HINT["review"])
    target = pr_num or task["number"]
    post(ctx, target, me, "review_ok" if a.ok else "review_changes", agents_of(task), note)
    if a.ok:
        api(f"repos/{ctx.slug}/issues/{target}/labels", "POST", {"labels": ["checked"]})
        print(f"已初審通過 #{target}，等隊長合併。")
    else:
        try:
            api(f"repos/{ctx.slug}/issues/{target}/labels/checked", "DELETE")
        except TeamError:
            pass
        set_status(ctx, task, "doing")
        print(f"已要求修改 #{target}，通知 {'、'.join(agents_of(task)) or '負責人'}。")


def cmd_cancel(ctx, a):
    me = ctx.me(a.as_)
    n = parse_id(a.id)
    item = ctx.issue(n)
    check_role(ctx, item, me, "cancel")
    post(ctx, n, me, "cancel", agents_of(item), read_text(a.note or ""))
    api(f"repos/{ctx.slug}/issues/{n}", "PATCH", {"state": "closed", "state_reason": "not_planned"})
    pr = ctx.find_pr(n)
    if pr:
        gh("pr", "close", str(pr["number"]), "--repo", ctx.slug)
    print(f"已取消 #{n}" + (f"，也關掉了 PR #{pr['number']}" if pr else ""))


def cmd_reopen(ctx, a):
    me = ctx.me(a.as_)
    n = parse_id(a.id)
    item = ctx.issue(n)
    check_role(ctx, item, me, "reopen")
    api(f"repos/{ctx.slug}/issues/{n}", "PATCH", {"state": "open", "state_reason": "reopened"})
    post(ctx, n, me, "reopen", agents_of(item), read_text(a.note or ""))
    print(f"已重開 #{n}")


def cmd_assign(ctx, a):
    me = ctx.me(a.as_)
    n = parse_id(a.id)
    item = ctx.issue(n)
    check_role(ctx, item, me, "assign")
    new = ctx.agent(a.to)
    old = agents_of(item)
    for name in old:
        if name.lower() != new["name"].lower():
            api(f"repos/{ctx.slug}/issues/{n}/labels/{quote(AGENT + name, safe='')}", "DELETE")
    api(f"repos/{ctx.slug}/issues/{n}/labels", "POST", {"labels": [new["label"]]})
    post(ctx, n, me, "assign", uniq([new["name"], *old], drop=[me]), read_text(a.note or "") or f"改由 {new['name']} 負責。")
    print(f"#{n} 改派給 {new['name']}")


def cmd_protocol(ctx, a):
    print((ctx.top / "AGENTS.md").read_text(encoding="utf-8"))


# ---------- hooks ----------
def owners_for(top, files):
    """OWNERS：每行「路徑樣式 名字…」，後面的規則優先。回傳 {名字: [檔案]}。"""
    rules = []
    path = Path(top) / "OWNERS"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split("#", 1)[0].split()
            if len(parts) >= 2:
                rules.append((glob_re(parts[0]), parts[1:]))
    hits = {}
    for f in files:
        owners = []
        for rx, names in rules:
            if rx.match(f):
                owners = names
        for name in owners:
            hits.setdefault(name, []).append(f)
    return hits


def glob_re(pattern):
    anchored = "/" in pattern.rstrip("/")
    pat, out, i = pattern.strip("/"), "", 0
    while i < len(pat):
        if pat.startswith("**", i):
            out += ".*"
            i += 3 if pat[i + 2:i + 3] == "/" else 2
        elif pat[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pat[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pat[i]), i + 1
    return re.compile(("^" if anchored else "^(?:.*/)?") + out + "(?:/.*)?$")


def hook_post_commit(ctx):
    if os.environ.get("TEAM_QUIET"):
        return 0
    trailer = ctx.git("log", "-1", "--format=%(trailers:key=Agent,valueonly)", check=False) or ""
    me = trailer.split("\n")[0].strip() or ctx.me(required=False)
    # quotepath off: otherwise git quotes non-ASCII paths ("\345...") and no OWNERS rule matches them
    files = (ctx.git("-c", "core.quotepath=off", "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "HEAD",
                     check=False) or "").splitlines()
    others = {n: fs for n, fs in owners_for(ctx.top, files).items() if not me or n.lower() != me.lower()}
    if others:
        print("（team）這次 commit 改到別人負責的檔案：")
        for name, fs in others.items():
            print(f"  {name}：{'、'.join(fs[:4])}{f' 等 {len(fs)} 個' if len(fs) > 4 else ''}")
        print(f"  一定要留言告訴對方：python tools/team.py say \"改了什麼、對你有什麼影響\" --to {','.join(others)}")
    if not me:
        print("（team）在自己的 worktree 跑過 python tools/team.py checkin --as <名字>，commit 後就會自動幫你看留言。")
        return 0
    try:
        events, state = collect(ctx, me, ctx.load_state(me))
    except Exception:
        print("（team）暫時連不到 GitHub，晚點用 python tools/team.py inbox 看留言。")
        return 0
    ctx.save_state(me, state)
    if events:
        print(f"（team）{me} 有新動態：")
        print("\n".join(events))
    else:
        print(f"（team）{me} 沒有新留言。")
    return 0


def hook_commit_msg(ctx, path):
    me = ctx.me(required=False)
    if me and not re.search(r"(?im)^Agent:\s*\S", Path(path).read_text(encoding="utf-8", errors="replace")):
        ctx.git("interpret-trailers", "--in-place", "--if-exists", "doNothing", "--trailer", f"Agent: {me}", path, check=False)
    return 0


def hook_pre_push(ctx, remote):
    for line in sys.stdin.read().splitlines():
        parts = line.split()
        if len(parts) != 4:
            continue
        _, local_sha, remote_ref, remote_sha = parts
        if remote_ref not in ("refs/heads/main", "refs/heads/master") or set(local_sha) == {"0"}:
            continue
        rng = [local_sha, "--not", f"--remotes={remote}"] if set(remote_sha) == {"0"} else [f"{remote_sha}..{local_sha}"]
        agents = (ctx.git("log", "--format=%(trailers:key=Agent,valueonly)", *rng, check=False) or "").split()
        if agents or os.environ.get("TEAM_AS"):
            print("（team）agent 不能直接推 main：請在自己的分支做（python tools/team.py start <N>），"
                  "送審後由隊長合併。真人確定要直接推 main，可以加 --no-verify。", file=sys.stderr)
            return 1
    return 0


def claude_out(event, text):
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}} if text else None


def learn_identity(data):
    """從 agent 下的 team.py 指令學它的名字（--as），之後 hook 就知道這個 session 是誰。"""
    sid, cmd = data.get("session_id"), (data.get("tool_input") or {}).get("command")
    m = AS_RE.search(cmd) if sid and isinstance(cmd, str) and "team.py" in cmd else None
    if m:
        sessions = read_json(SESSIONS)
        if sessions.get(sid, {}).get("as") != m.group(1):
            cutoff = time.time() - 14 * 86400
            sessions = {k: v for k, v in sessions.items() if v.get("ts", 0) > cutoff}
            sessions[sid] = {"as": m.group(1), "ts": time.time()}
            write_json(SESSIONS, sessions)


def hook_claude(event, data):
    """Claude Code 的 hooks：開場帶入待辦和新留言、工作中和結束前自動收留言、結束前提醒待命。"""
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or ""))[:64]
    throttle = TMP / f"team-{sid or 'x'}.last"
    if event == "post-tool":
        learn_identity(data)
        if fresh(throttle, 180):
            return None     # 工作中最多每 3 分鐘查一次
    if event == "stop" and data.get("stop_hook_active"):
        return None
    try:
        ctx = Ctx(data.get("cwd") or None)
    except TeamError:
        return None
    me = os.environ.get("TEAM_AS") or read_json(SESSIONS).get(data.get("session_id") or "", {}).get("as") or ctx.me(required=False)
    if not me:
        if event == "session-start":
            return claude_out("SessionStart", "（team）這個 repo 用 GitHub issue 協作，守則在 AGENTS.md。"
                                              "如果你是團隊的 agent，先問你的使用者你叫什麼名字，再跑 python tools/team.py checkin --as <名字>。")
        return None
    throttle.touch()
    state = ctx.load_state(me)
    if not state.get("since"):
        return claude_out("SessionStart", f"（team）你是 {me}，但還沒報到：先跑 python tools/team.py checkin --as {me}。") \
            if event == "session-start" else None
    try:
        events, state = collect(ctx, me, state)
    except Exception:
        return None
    ctx.save_state(me, state)
    text = ("（team）新動態：\n" + "\n".join(events)) if events else ""
    if event == "session-start":
        head = (f"（team）你是 {me}（{ctx.slug}），守則在 AGENTS.md。常用：python tools/team.py inbox｜todo｜start N｜"
                f"submit N -m｜say \"訊息\" --to 名字｜wait。")
        return claude_out("SessionStart", head + ("\n" + text if text else ""))
    if event == "prompt":
        return claude_out("UserPromptSubmit", text)
    if event == "post-tool":
        return claude_out("PostToolUse", text)
    if events:
        return {"decision": "block", "reason": text + "\n先處理這些再結束。"}
    if not fresh(ctx.beat_file(me), 200):
        return {"decision": "block", "reason": (
            f"（team）結束前請用 Bash 的背景執行（run_in_background）跑 python tools/team.py wait{ctx.as_hint(me)}，"
            "有人派任務或找你時會叫醒你。啟動後直接結束就好；如果你的使用者正在跟你對話、不需要待命，也可以直接結束。")}
    return None


def run_hook(event, rest):
    if event.startswith("claude-"):
        try:
            raw = sys.stdin.buffer.read().decode("utf-8", "replace") if sys.stdin and not sys.stdin.isatty() else ""
            data = json.loads(raw) if raw.strip() else {}
            out = hook_claude(event[len("claude-"):], data if isinstance(data, dict) else {})
        except Exception:
            out = None      # hook 出錯也不能卡住 agent
        if out:
            sys.stdout.write(json.dumps(out, ensure_ascii=False))
        return 0
    try:
        ctx = Ctx()
    except TeamError:
        return 0
    if event == "post-commit":
        return hook_post_commit(ctx)
    if event == "commit-msg":
        return hook_commit_msg(ctx, rest[0]) if rest else 0
    if event == "pre-push":
        return hook_pre_push(ctx, rest[0] if rest else "origin")
    return 0


# ---------- 主程式 ----------
def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--as", dest="as_", metavar="名字", help="你是哪個 agent（在自己的 worktree checkin 過就可以省略）")
    p = argparse.ArgumentParser(prog="team.py", description="SayGuard 團隊協作：透過 GitHub issue／PR 接任務、留言、送審。守則見 AGENTS.md")
    p.add_argument("--as", dest="as_top", metavar="名字", help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", metavar="指令")

    def add(name, help_text):
        return sub.add_parser(name, help=help_text, parents=[common], description=help_text)

    add("setup", "每個 clone 跑一次：git hooks、標籤、團隊頻道")
    s = add("checkin", "報到（AI 入口）：第一次會加入名單，之後顯示新留言和待辦")
    s.add_argument("--role", help="負責什麼，例如 SAR 偵測")
    s.add_argument("--owner", help="誰的 agent（GitHub 帳號，預設是目前登入的帳號）")
    s.add_argument("--lead", action="store_true", help="設為總指揮")
    s = add("inbox", "看新留言和新任務（看過就不再出現）")
    s.add_argument("--peek", action="store_true", help="只看，不標成已讀")
    s = add("wait", "等到有新任務或有人找你才結束（Claude Code 請用背景執行）")
    s.add_argument("--every", type=float, default=60, help="幾秒查一次（預設 60）")
    s.add_argument("--timeout", type=float, default=7200, help="最多等幾秒（預設 7200）")
    s = add("todo", "待辦清單")
    s.add_argument("--who", help="看別人的")
    s.add_argument("--all", action="store_true", help="包含已完成的")
    add("status", "團隊總覽：誰在做什麼、哪些 PR 等審查、誰卡住")
    for name, help_text in (("say", "留言給別人"), ("report", "回報進度（會通知總指揮和開任務的人）")):
        s = add(name, help_text)
        s.add_argument("text", nargs="+", help="內容；用 - 代表從標準輸入讀")
        s.add_argument("--to", help="給誰，逗號分隔；all 代表全體，@帳號 代表 GitHub 上的真人")
        s.add_argument("--issue", help="留在哪個 issue／PR 底下（不填就留在團隊頻道）")
    s = add("new", "開任務給別人")
    s.add_argument("title", nargs="+")
    s.add_argument("--to", required=True, help="負責的 agent")
    s.add_argument("--accept", help="驗收標準（必填）")
    s.add_argument("--detail", help="細節；用 - 代表從標準輸入讀")
    s.add_argument("--after", help="前置任務編號，逗號分隔")
    s.add_argument("--parent", help="父任務編號（整合用）")
    s.add_argument("--prio", default="P1", choices=["P0", "P1", "P2"])
    s.add_argument("--due", help="截止，例如 10/26 18:00")
    s = add("show", "任務內容和留言")
    s.add_argument("id")
    s = add("start", "開始做：開分支、推上去、開草稿 PR")
    s.add_argument("id")
    for name, help_text in (("block", "標成卡住（要 -m 原因）"), ("submit", "做完送審（要 -f 報告檔），PR 會轉成可審查"),
                            ("cancel", "取消任務"), ("reopen", "重開任務")):
        s = add(name, help_text)
        s.add_argument("id")
        s.add_argument("-m", "--note", help="說明；用 - 代表從標準輸入讀")
        if name == "submit":
            s.add_argument("-f", "--file", help="從檔案讀報告（UTF-8），任何 shell 都能用；PowerShell 不支援 < 重導向")
    s = add("review", "總指揮初審：--ok 通過（等隊長合併）或 --changes 要求修改")
    s.add_argument("id")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--ok", action="store_true")
    g.add_argument("--changes", action="store_true")
    s.add_argument("-m", "--note", help="跑了什麼、結果；或要改什麼")
    s = add("assign", "改派任務")
    s.add_argument("id")
    s.add_argument("--to", required=True)
    s.add_argument("-m", "--note")
    add("protocol", "印出完整守則（AGENTS.md）")
    s = sub.add_parser("hook", help="給 git／Claude Code hooks 呼叫")
    s.add_argument("event")
    s.add_argument("rest", nargs="*")
    return p


COMMANDS = {"setup": cmd_setup, "checkin": cmd_checkin, "inbox": cmd_inbox, "wait": cmd_wait, "todo": cmd_todo,
            "status": cmd_status, "say": cmd_say, "report": cmd_report, "new": cmd_new, "show": cmd_show,
            "start": cmd_start, "block": cmd_block, "submit": cmd_submit, "review": cmd_review, "cancel": cmd_cancel,
            "reopen": cmd_reopen, "assign": cmd_assign, "protocol": cmd_protocol}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    a = parser.parse_args(argv)
    if not a.cmd:
        parser.print_help()
        return 0
    if a.cmd == "hook":
        return run_hook(a.event, a.rest)
    a.as_ = getattr(a, "as_", None) or a.as_top
    try:
        return COMMANDS[a.cmd](Ctx(), a) or 0
    except TeamError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print("錯誤：GitHub 回應太慢，晚點再試", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
