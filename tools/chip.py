#!/usr/bin/env python3
"""共用晶片機的任務工具。每個任務都有標註和主人，斷線也會繼續跑；你還有任務在跑時，新任務會被擋下。

    python tools/chip.py status                     晶片現在誰在用、你有哪些任務
    python tools/chip.py jobs [--all]               任務清單（含沒有標註的程式）
    python tools/chip.py start i6-eval -- python hailo/eval_chip.py site
                                                    在背景開任務，斷線也會繼續跑
    python tools/chip.py logs i6-eval [-f]          看任務輸出，斷線後用這個接回去
    python tools/chip.py stop i6-eval               停掉自己的任務；已中斷的任務則標記成處理過
    python tools/chip.py run -- hailortcli scan     前景跑一分鐘內的短指令，不存輸出

start 和 run 預設要佔晶片；--wait 排隊；--no-chip 不用晶片。先確認舊任務，真的要同時跑才加 --also。
要先設定 SAYGUARD_USER 才分得出任務是誰的。規則見 CONTRIBUTING.md。
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sayguard.chiplock import HELD_ENV, ChipLock, describe, holder, lock_path, who_am_i  # noqa: E402

WAIT_EVERY_S = 5.0
KEEP_FINISHED_S = 7 * 24 * 3600
LONG_TASK_S = 30 * 60
STARTING_S = 10.0       # a job whose supervisor has not recorded itself yet
SETTLE_S = 5.0          # killing a job resets the device for a moment
KILL_WAIT_S = 10.0
WATCHED = ("python", "hailortcli", "hailo-ollama", "hailo_usb_loader")
VIEWERS = ("jobs", "status", "logs")
TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$")


def jobs_dir() -> Path:
    return lock_path().parent / "chip_jobs"


def _retry(fn):
    """Windows refuses to replace or open a file for a moment while another process has it open."""
    for _ in range(40):
        try:
            return fn()
        except PermissionError:
            time.sleep(0.05)
    return fn()


def save(job: dict) -> None:
    p = Path(job["file"])
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
    _retry(lambda: os.replace(tmp, p))


def read_job(path) -> dict | None:
    try:
        job = json.loads(_retry(lambda: Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
    job["file"] = str(path)
    return job


def load_all() -> list[dict]:
    jobs = [read_job(p) for p in sorted(jobs_dir().glob("*.json"))] if jobs_dir().is_dir() else []
    return [j for j in jobs if j]


def _running(p) -> bool:
    """A zombie has exited and holds nothing; only its parent has yet to collect the exit code."""
    import psutil
    if not p.is_running():
        return False
    try:
        return p.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:        # cannot look at it, so it must count as running
        return True


def _process(pid, created):
    import psutil
    if not pid or not created:
        return None
    try:
        p = psutil.Process(pid)
        return p if abs(p.create_time() - created) < 2 and _running(p) else None
    except psutil.Error:
        return None


def supervisor_of(job: dict):
    return _process(job.get("pid"), job.get("created"))


def task_of(job: dict):
    return _process(job.get("child_pid"), job.get("child_created"))


def is_starting(job: dict) -> bool:
    return job.get("state") != "done" and not job.get("pid") and time.time() - job["started"] < STARTING_S


def is_alive(job: dict) -> bool:
    if job.get("state") == "done":
        return False
    return is_starting(job) or supervisor_of(job) is not None or task_of(job) is not None


def is_orphan(job: dict) -> bool:
    """The supervisor is gone, so the lock is free, but the task is still running."""
    return job.get("state") != "done" and supervisor_of(job) is None and task_of(job) is not None


def is_interrupted(job: dict) -> bool:
    return job.get("state") != "done" and not is_alive(job)


def state_of(job: dict) -> str:
    if job.get("state") == "done":
        if job.get("interrupted"):
            return "中斷了（已處理）"
        return "已停止" if job.get("stopped") else f"跑完（exit {job.get('exit_code')}）"
    if is_orphan(job):
        return "主程式不見了但任務還在跑，晶片鎖已失效，用 stop 停掉"
    if is_starting(job):
        return "開始中"
    if not is_alive(job):
        return "中斷了（程式已不在，沒有正常結束）"
    if job.get("state") == "queued":
        return "排隊等晶片"
    long = job.get("chip") and time.time() - job["started"] > LONG_TASK_S
    return "執行中，已超過 30 分鐘" if long else "執行中"


def fmt_job(job: dict) -> str:
    mins = (time.time() - job["started"]) / 60
    chip = "佔晶片" if job.get("chip") else "不用晶片"
    return (f"  [{job['tag']}] {job['owner']}｜{state_of(job)}｜{chip}｜{mins:.0f} 分鐘前開始｜PID {job.get('pid')}\n"
            f"      {' '.join(job['command'])}")


def mine(jobs: list[dict]) -> list[dict]:
    me = who_am_i().casefold()
    return [j for j in jobs if j["owner"].casefold() == me]


def holder_now() -> dict | None:
    """Who holds the chip, counting a task that outlived its supervisor and so its lock."""
    h = holder()
    if h is not None:
        return h
    for j in load_all():
        if j.get("chip") and is_orphan(j):
            return {"who": j["owner"], "what": f"[{j['tag']}] {' '.join(j['command'])}（鎖已失效）",
                    "pid": j.get("child_pid"), "since": j["started"]}
    return None


def ahead_of(job: dict | None) -> list[dict]:
    """Live chip jobs queued before this one (all of them when job is None)."""
    return [j for j in load_all() if j.get("chip") and j.get("state") == "queued" and j.get("wait") and is_alive(j)
            and (job is None or (j["file"] != job["file"] and j["started"] < job["started"]))]


def resolved(command: list[str]) -> list[str]:
    """Windows looks beside the running interpreter before PATH, which in a venv is the base Python."""
    return [shutil.which(command[0]) or command[0], *command[1:]]


def child_env(chip: bool) -> dict:
    env = {**os.environ, "PYTHONUTF8": "1"}     # task logs are read back as UTF-8
    env.pop(HELD_ENV, None)
    if chip:
        env[HELD_ENV] = "1"
    return env


def need_owner() -> bool:
    if os.environ.get("SAYGUARD_USER"):
        return False
    print("先報名字：共用機上跑共用資料夾的 env.ps1 <名字>，每次登入都要；其他機器設定 SAYGUARD_USER。"
          "用 ssh 一次跑一個指令時，env.ps1 要和指令寫在同一行。", file=sys.stderr)
    return True


def block_if_i_have_jobs(a) -> bool:
    """每次開新任務前先確認自己舊的任務。"""
    jobs = mine(load_all())
    for j in jobs:
        if is_interrupted(j):
            print(f"注意：[{j['tag']}] 中斷了。先看輸出（logs {j['tag']}），處理過就跑 stop {j['tag']}。", file=sys.stderr)
    alive = [j for j in jobs if is_alive(j)]
    if not alive or a.also:
        return False
    print("你還有任務在跑，先確認它們還需要嗎（斷線不會停掉任務）：", file=sys.stderr)
    for j in alive:
        print(fmt_job(j), file=sys.stderr)
    print("看輸出：python tools/chip.py logs <標註>　不要了：python tools/chip.py stop <標註>\n"
          "確定要同時跑：加 --also", file=sys.stderr)
    return True


def tag_is_taken(tag: str) -> bool:
    """One tag means one unfinished job; otherwise logs and stop would act on the wrong one."""
    for j in mine(load_all()):
        if j["tag"] != tag:
            continue
        if is_alive(j):
            print(f"[{tag}] 還在跑，換一個標註。", file=sys.stderr)
            return True
        if is_interrupted(j):
            print(f"[{tag}] 中斷的紀錄還沒處理，處理過才能再開同名任務。", file=sys.stderr)
            return True
    return False


@contextlib.contextmanager
def owner_gate():
    """One person's checks and new job record happen one at a time, so two parallel starts cannot both pass."""
    jobs_dir().mkdir(parents=True, exist_ok=True)
    gate = ChipLock(jobs_dir() / f"{who_am_i().casefold()}.gate")
    end = time.time() + 15
    while not gate.acquire("chip.py") and time.time() < end:
        time.sleep(0.1)
    try:
        yield
    finally:
        gate.release()


def new_job(tag: str, command: list[str], chip: bool, wait: bool) -> dict:
    jobs_dir().mkdir(parents=True, exist_ok=True)
    owner, stamp = who_am_i(), time.strftime("%Y%m%d-%H%M%S")
    base = jobs_dir() / f"{owner}-{tag}-{stamp}-{os.getpid()}"
    return {"file": str(base) + ".json", "log": str(base) + ".log", "owner": owner, "tag": tag, "command": command,
            "cwd": os.getcwd(), "chip": chip, "wait": wait, "started": time.time(), "state": "queued"}


def prune() -> None:
    """Your own finished or interrupted records older than a week."""
    now = time.time()
    for j in mine(load_all()):
        done_long_ago = j.get("state") == "done" and now - j.get("ended", 0) > KEEP_FINISHED_S
        if done_long_ago or (is_interrupted(j) and now - j["started"] > KEEP_FINISHED_S):
            for f in (j["file"], j.get("log")):
                with contextlib.suppress(OSError, TypeError):
                    os.remove(f)
    for tmp in jobs_dir().glob("*.tmp") if jobs_dir().is_dir() else []:
        with contextlib.suppress(OSError):
            if now - tmp.stat().st_mtime > KEEP_FINISHED_S:
                tmp.unlink()


def print_holder(h: dict | None) -> None:
    if h is None:
        print("晶片閒置，可以用")
    elif h.get("unusable"):
        print(f"看不出誰在用晶片：{h['what']}")
    else:
        print(f"晶片使用中：{describe(h)}")


def cmd_status(_a) -> int:
    if need_owner():
        return 4
    print_holder(holder_now())
    me = [j for j in mine(load_all()) if j.get("state") != "done"]
    print(f"{who_am_i()} 的任務：" + ("沒有在跑的" if not me else ""))
    for j in me:
        print(fmt_job(j))
    print(f"（紀錄在 {jobs_dir()}）")
    return 0


def _is_viewer(cmdline: list[str]) -> bool:
    """chip.py's own read-only commands are not work anyone left behind."""
    for i, arg in enumerate(cmdline[:-1]):
        if Path(arg).name == "chip.py" and cmdline[i + 1] in VIEWERS:
            return True
    return False


def untagged(jobs: list[dict]) -> list[dict]:
    """Chip-related programs in this account that no task owns: the ones a dropped connection leaves behind."""
    import psutil
    known: set[int] = set()
    for j in jobs:
        if j.get("state") == "done":
            continue
        for p in (supervisor_of(j), task_of(j)):
            if p is None:
                continue
            known.add(p.pid)
            with contextlib.suppress(psutil.Error):
                known.update(c.pid for c in p.children(recursive=True))
                up = p.parent()         # the venv launcher of a job that recorded the real interpreter
                if up is not None and up.name() == p.name():
                    known.add(up.pid)
    me = psutil.Process()
    known.add(me.pid)
    known.update(p.pid for p in me.parents())
    known.update(c.pid for c in me.children(recursive=True))
    user = me.username()
    out = []
    for p in psutil.process_iter(["pid", "name", "username", "cmdline", "create_time"]):
        info = p.info
        if (info["pid"] in known or info["username"] != user or not (info["name"] or "").lower().startswith(WATCHED)
                or _is_viewer(info["cmdline"] or []) or not _running(p)):
            continue
        try:
            info["owner"] = p.environ().get("SAYGUARD_USER") or "不明"
        except psutil.Error:
            info["owner"] = "不明"
        out.append(info)
    return out


def cmd_jobs(a) -> int:
    if not a.all and need_owner():
        return 4
    if not a.all:
        prune()
    jobs = load_all()
    print_holder(holder_now())
    shown = jobs if a.all else mine(jobs)
    print(("全部任務" if a.all else f"{who_am_i()} 的任務") + "：" + ("沒有" if not shown else ""))
    for j in shown:
        print(fmt_job(j))
    if not a.all and not any(is_alive(j) for j in shown) and any(is_alive(j) for j in jobs):
        print("其他名字還有任務在跑。如果你換過名字，用 jobs --all 找找看。")
    stray = untagged(jobs)
    if stray:
        print("沒有標註的 Python 或 Hailo 程式（可能是斷線留下的）：")
        for p in stray:
            mins = (time.time() - p["create_time"]) / 60
            print(f"  PID {p['pid']}｜{p['owner']}｜{mins:.0f} 分鐘前開始｜{' '.join(p['cmdline'] or [p['name']])[:110]}")
    return 0


def spawn_supervisor(job: dict) -> int:
    log = open(job["log"], "ab")
    args = [sys.executable, str(Path(__file__).resolve()), "_supervise", job["file"]]
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": subprocess.STDOUT, "close_fds": True}
    if os.name == "nt":
        # Not DETACHED_PROCESS: a venv's python.exe is a launcher that starts the real interpreter, and a program
        # started from no console at all opens a new visible window. A hidden console of its own gets inherited.
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            return subprocess.Popen(args, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kw).pid
        except OSError:      # this session's job does not allow leaving it
            return subprocess.Popen(args, creationflags=flags, **kw).pid
    return subprocess.Popen(args, start_new_session=True, **kw).pid


def busy_message(h: dict | None) -> str:
    if h is not None:
        return f"晶片使用中：{describe(h)}\n要排隊就加 --wait。"
    return "還有人在排隊等晶片。要排隊就加 --wait。"


def chip_is_taken() -> tuple[bool, dict | None]:
    h = holder_now()
    if h is not None and h.get("unusable"):
        h = None
    return h is not None or bool(ahead_of(None)), h


def cmd_start(a) -> int:
    if not a.command or not TAG_RE.match(a.tag):
        print("用法：python tools/chip.py start <標註> -- <指令>，標註只用英數字和 - _ .，建議帶 issue 編號，例如 i6-eval",
              file=sys.stderr)
        return 2
    if need_owner():
        return 4
    import psutil
    chip = not a.no_chip
    with owner_gate():
        if block_if_i_have_jobs(a):
            return 4
        if tag_is_taken(a.tag):
            return 4
        if chip and not a.wait:
            taken, h = chip_is_taken()
            if taken:
                print(busy_message(h), file=sys.stderr)
                return 3
        job = new_job(a.tag, a.command, chip, a.wait)
        save(job)
        pid = spawn_supervisor(job)
        job["pid"], job["created"] = pid, psutil.Process(pid).create_time()
        save(job)
    if chip and not a.wait:     # someone can still take the chip first: report that here, not only in the log
        end = time.time() + 10
        while time.time() < end:
            now = read_job(job["file"]) or job
            if now.get("state") != "queued":
                if now.get("lost_chip"):
                    print(busy_message(holder_now()), file=sys.stderr)
                    return 3
                break
            time.sleep(0.2)
    print(f"已開任務 [{a.tag}]，斷線也會繼續跑。\n  看輸出：python tools/chip.py logs {a.tag} -f\n"
          f"  停掉：python tools/chip.py stop {a.tag}")
    return 0


def cmd_supervise(a) -> int:
    import psutil
    job = None
    for _ in range(50):         # the parent records our PID right after starting us
        job = read_job(a.file)
        if job and job.get("pid"):
            break
        time.sleep(0.1)
    else:
        me = psutil.Process()
        job.update(pid=me.pid, created=me.create_time())
        save(job)
    lock = ChipLock()
    what = f"[{job['tag']}] {' '.join(job['command'])}"
    if job["chip"]:
        while ahead_of(job) or holder_now_blocks() or not lock.acquire(what):
            if not job.get("wait"):
                print("晶片被別人先佔走了，任務沒有跑。", flush=True)
                job.update(state="done", exit_code=3, lost_chip=True, ended=time.time())
                save(job)
                return 3
            time.sleep(WAIT_EVERY_S)
    job["state"] = "running"
    save(job)
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    code = 127
    try:
        proc = subprocess.Popen(resolved(job["command"]), cwd=job["cwd"], env=child_env(job["chip"]),
                                stdin=subprocess.DEVNULL, **kw)
        _record_child(job, proc)
        code = proc.wait()
    except OSError as e:
        print(f"跑不起來：{e}", flush=True)
    finally:
        lock.release()
    job.update(state="done", exit_code=code, ended=time.time())
    save(job)
    return code


def holder_now_blocks() -> bool:
    """A task that lost its lock still has the device, so the free lock must not be taken."""
    return any(j.get("chip") and is_orphan(j) for j in load_all())


def _record_child(job: dict, proc) -> None:
    import psutil
    with contextlib.suppress(OSError, psutil.Error):    # bookkeeping must not stop a task that is already running
        job.update(child_pid=proc.pid, child_created=psutil.Process(proc.pid).create_time())
        save(job)


def latest_mine(tag: str) -> dict | None:
    found = [j for j in mine(load_all()) if j["tag"] == tag]
    return max(found, key=lambda j: (is_alive(j), j["started"])) if found else None


def cmd_logs(a) -> int:
    if need_owner():
        return 4
    job = latest_mine(a.tag)
    if job is None:
        print(f"你沒有叫 [{a.tag}] 的任務。", file=sys.stderr)
        return 1
    print(f"[{a.tag}] {state_of(job)}（{job.get('log') or '不存輸出'}）")
    if not job.get("log"):
        print("這個任務是用 run 開的，輸出只在它自己的視窗；要留輸出請用 start。")
        return 0
    with open(job["log"], "rb") as f:
        print("\n".join(f.read().decode("utf-8", "replace").splitlines()[-a.lines:]))
        while a.follow:
            chunk = f.read()
            if chunk:
                sys.stdout.write(chunk.decode("utf-8", "replace"))
                sys.stdout.flush()
            else:
                if not is_alive(read_job(job["file"]) or job):
                    break
                time.sleep(1)
    return 0


def _kill_tree(root) -> list[int]:
    """Parents first and all at once, so no parent sees a child die and starts its next step. Returns survivors."""
    import psutil
    try:
        tree = root.children(recursive=True)
    except psutil.Error:
        tree = []
    procs = [root, *tree]
    for p in procs:
        with contextlib.suppress(psutil.Error):
            p.kill()
    deadline = time.monotonic() + KILL_WAIT_S
    while True:
        alive = [p for p in procs if _running(p)]
        if not alive:
            return []
        if time.monotonic() > deadline:
            return [p.pid for p in alive]
        time.sleep(0.1)


def cmd_stop(a) -> int:
    if need_owner():
        return 4
    job = latest_mine(a.tag)
    if job is None or job.get("state") == "done":
        print(f"你沒有在跑的 [{a.tag}]。別人的任務不要停，先問本人。", file=sys.stderr)
        return 1
    if is_interrupted(job):
        job.update(state="done", interrupted=True, exit_code=None, ended=time.time())
        save(job)
        print(f"[{a.tag}] 已經停了，標記成處理過。")
        return 0
    if is_starting(job):
        print("任務正在開，等幾秒再試。", file=sys.stderr)
        return 1
    for p in (task_of(job), supervisor_of(job)):    # the task first: its supervisor keeps the lock until it is gone
        if p is None:
            continue
        stuck = _kill_tree(p)
        if stuck:
            print(f"PID {stuck} 停不掉，任務紀錄保留，等一下再試一次，還是不行就找隊長。", file=sys.stderr)
            return 1
    job.update(state="done", stopped=True, exit_code=None, ended=time.time())
    save(job)
    print(f"已停掉 [{a.tag}]。")
    if job.get("chip"):         # keep others off the chip while the device comes back
        lock = ChipLock()
        if lock.acquire(f"[{a.tag}] 停止後等裝置恢復"):
            time.sleep(SETTLE_S)
            lock.release()
    return 0


def cmd_run(a) -> int:
    if not a.command:
        print("要跑什麼？例如：python tools/chip.py run -- hailortcli scan", file=sys.stderr)
        return 2
    if a.tag and not TAG_RE.match(a.tag):
        print("標註只用英數字和 - _ .", file=sys.stderr)
        return 2
    if need_owner():
        return 4
    import psutil
    tag = a.tag or re.sub(r"[^A-Za-z0-9_.-]", "-", f"run-{Path(a.command[0]).stem}")[:40]
    chip = not a.no_chip
    what = f"[{tag}] {' '.join(a.command)}"
    lock = ChipLock()
    with owner_gate():
        if block_if_i_have_jobs(a) or tag_is_taken(tag):
            return 4
        got = True
        if chip:
            taken, h = chip_is_taken()
            got = not taken and lock.acquire(what)
            if not got and not a.wait:
                print(busy_message(h or holder()), file=sys.stderr)
                return 3
        job = new_job(tag, a.command, chip, a.wait)
        me = psutil.Process()
        job.update(log=None, pid=me.pid, created=me.create_time(), state="running" if got else "queued")
        save(job)
    code = 127
    try:
        shown = None
        while not got:      # recorded before waiting, so a dropped connection cannot leave a hidden waiter
            h = holder_now() or {}
            if h.get("pid") != shown:
                print(f"排隊中，晶片現在是 {describe(h)}", file=sys.stderr, flush=True)
                shown = h.get("pid")
            time.sleep(WAIT_EVERY_S)
            got = not ahead_of(job) and not holder_now_blocks() and lock.acquire(what)
        job["state"] = "running"
        save(job)
        proc = subprocess.Popen(resolved(a.command), env=child_env(chip))
        _record_child(job, proc)
        code = proc.wait()
    except FileNotFoundError:
        print(f"找不到指令：{a.command[0]}", file=sys.stderr)
    finally:
        lock.release()
        job.update(state="done", exit_code=code, ended=time.time())
        save(job)
    return code


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    os.environ.pop(HELD_ENV, None)      # chip.py's own locks are real, even when a task runs it
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="晶片誰在用、你有哪些任務").set_defaults(func=cmd_status)
    j = sub.add_parser("jobs", help="任務清單")
    j.add_argument("--all", action="store_true", help="看所有人的")
    j.set_defaults(func=cmd_jobs)
    s = sub.add_parser("start", help="在背景開任務，斷線也會繼續跑")
    s.add_argument("tag", help="任務標註，建議帶 issue 編號，例如 i6-eval")
    r = sub.add_parser("run", help="前景跑一分鐘內的短指令，不存輸出")
    r.add_argument("--tag", help="任務標註")
    for x in (s, r):
        x.add_argument("--wait", action="store_true", help="有人在用就排隊")
        x.add_argument("--no-chip", action="store_true", help="這個任務不用晶片")
        x.add_argument("--also", action="store_true", help="確認過舊任務，要同時跑")
    s.set_defaults(func=cmd_start)
    r.set_defaults(func=cmd_run)
    lg = sub.add_parser("logs", help="看任務輸出，斷線後用這個接回去")
    lg.add_argument("tag")
    lg.add_argument("-n", "--lines", type=int, default=30)
    lg.add_argument("-f", "--follow", action="store_true")
    lg.set_defaults(func=cmd_logs)
    st = sub.add_parser("stop", help="停掉自己的任務；已中斷的任務則標記成處理過")
    st.add_argument("tag")
    st.set_defaults(func=cmd_stop)
    sv = sub.add_parser("_supervise")
    sv.add_argument("file")
    sv.set_defaults(func=cmd_supervise)
    argv = sys.argv[1:]
    cut = argv.index("--") if "--" in argv else len(argv)      # everything after -- is the task's own command
    a = ap.parse_args(argv[:cut])
    a.command = argv[cut + 1:]
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
