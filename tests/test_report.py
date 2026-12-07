"""Report stats and fallbacks on a synthetic event store (no models, no network)."""
from __future__ import annotations

import json
import time

import pytest

from sayguard.events import CAMERA_OFFLINE, CAMERA_ONLINE, EventStore
from sayguard.report import action_issues, build_report, compute_stats, unsupported_numbers
from sayguard.types import Event

CAMS = [{"id": "cam01", "name": "Gate A", "zone": "entrance"},
        {"id": "cam03", "name": "Scaffold North", "zone": "zone_a"},
        {"id": "cam10", "name": "Site Office", "zone": "office"}]
HELMET = ("r_helmet", "Hard hat required on site", "no_helmet", "high", "Person without a hard hat")
FORK = ("r_fork", "Forklift proximity", "object_near_person", "medium", "Person within 3 m of a forklift")


def at(h: int, m: int) -> float:
    """Local wall-clock time on a fixed day, so hour buckets do not depend on the timezone."""
    return time.mktime((2026, 10, 18, h, m, 0, 0, 0, -1))


NOW = at(18, 0)
ROWS = [  # (cam, rule, verified, hh, mm)
    ("cam01", HELMET, True, 8, 5),
    ("cam01", HELMET, True, 8, 20),
    ("cam01", HELMET, None, 8, 45),
    ("cam01", HELMET, False, 9, 10),
    ("cam01", FORK, True, 13, 30),
    ("cam01", FORK, None, 14, 0),
    ("cam01", HELMET, False, 15, 15),
    ("cam03", HELMET, True, 10, 0),
    ("cam03", FORK, True, 10, 30),
    ("cam03", HELMET, None, 16, 40),
    ("cam03", HELMET, False, 8, 30),
    ("cam03", FORK, False, 11, 0),
]


def _event(i: int, cam: str, rule: tuple, verified: bool | None, ts: float) -> Event:
    rid, name, rtype, sev, msg = rule
    cam_name = next(c["name"] for c in CAMS if c["id"] == cam)
    return Event(id=f"e{i:02d}", ts=ts, cam_id=cam, cam_name=cam_name, zone="", rule_id=rid, rule_name=name,
                 rule_type=rtype, severity=sev, message=msg, verified=verified)


@pytest.fixture()
def store(tmp_path) -> EventStore:
    s = EventStore(tmp_path / "events.db", tmp_path / "snaps")
    for i, (cam, rule, ver, h, m) in enumerate(ROWS):
        s.add(_event(i, cam, rule, ver, at(h, m)))
    s.add(_event(99, "cam03", HELMET, True, NOW - 30 * 3600))   # outside the 24 h window
    return s


class FakeLLM:
    model = "fake-llm"

    def __init__(self, reply: str | None = None, error: Exception | None = None):
        self.reply, self.error, self.calls = reply, error, []

    def chat(self, messages, fmt=None, temperature=0.2, max_tokens=512):
        self.calls.append({"messages": messages, "temperature": temperature, "max_tokens": max_tokens})
        if self.error:
            raise self.error
        return self.reply


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_template_stats_and_markdown(store, lang):
    r = build_report(store, None, CAMS, lang, 24.0, now=NOW)
    s = r["stats"]
    assert r["generator"] == "template"
    assert (s["total"], s["confirmed"], s["false_alarms"], s["unchecked"], s["violations"]) == (12, 5, 4, 2, 8)
    assert s["not_applicable"] == 1                                # the unverified forklift alert
    assert s["by_camera"] == {"Gate A": 5, "Scaffold North": 3}
    assert s["false_alarms_by_camera"] == {"Gate A": 2, "Scaffold North": 2}
    assert s["by_rule"] == {"Hard hat required on site": 5, "Forklift proximity": 3}
    assert s["by_severity"] == {"high": 5, "medium": 3, "low": 0}
    assert s["hourly"][8] == 3 and sum(s["hourly"]) == 8          # the 08:30 false alarm is not counted
    assert s["peak_hour"] == "08:00-09:00" and s["peak_hour_count"] == 3
    assert s["busiest_camera"] == "Gate A" and s["top_rule"] == "Hard hat required on site"
    assert s["first_alert"].endswith("08:05") and s["last_alert"].endswith("16:40")
    assert s["cameras_total"] == 3 and s["cameras_with_violations"] == 2
    assert 1 <= len(s["examples"]) <= 3
    md = r["markdown"]
    assert "Gate A" in md
    assert ("在現場產生" if lang == "zh" else "generated on site") in md
    assert md.rstrip().endswith("*") and "\n_" not in md      # *italic* footer: the dashboard renders it
    heads = ["摘要", "重點發現", "建議措施", "系統"] if lang == "zh" else ["Summary", "Key findings", "Recommended actions", "System"]
    assert [md.index(f"## {h}") for h in heads] == sorted(md.index(f"## {h}") for h in heads)   # System comes last
    actions = md.split(f"## {heads[2]}")[1].split(f"## {heads[3]}")[0]
    assert sum(1 for line in actions.splitlines() if line.startswith("- ")) == 3
    if lang == "en":
        assert "4 alerts were filtered as false alarms by the double-check" in md
        assert "(5 confirmed by the double-check, 2 not yet checked, 1 not subject to the double-check)" in md
    else:
        assert "4 則經複核判定為誤報" in md
        assert "（複核確認 5 則、尚待複核 2 則、1 則屬不經複核的規則）" in md


def test_short_window_targets_hard_hat_camera(store):
    r = build_report(store, None, CAMS, "en", 6.0, now=NOW)
    s = r["stats"]
    assert (s["total"], s["false_alarms"], s["violations"]) == (4, 1, 3)
    assert s["busiest_camera"] == "Gate A" and s["busiest_camera_top_rule"] == "Forklift proximity"
    assert s["no_helmet_top_camera"] == "Scaffold North"
    assert "1 alert was filtered as a false alarm by the double-check" in r["markdown"]
    assert "spare hard hats and a reminder sign at Scaffold North" in r["markdown"]


def test_rules_never_double_checked_are_not_pending(tmp_path):
    """Only hard-hat alerts are double-checked: forklift alerts are violations, never 'awaiting re-check'."""
    s = EventStore(tmp_path / "e.db", tmp_path / "snaps")
    for i, (h, m) in enumerate([(9, 0), (9, 30), (10, 15)]):
        s.add(_event(i, "cam01", FORK, None, at(h, m)))
    r = build_report(s, None, CAMS, "en", now=NOW)
    st = r["stats"]
    assert (st["violations"], st["unchecked"], st["not_applicable"], st["confirmed"]) == (3, 0, 3, 0)
    assert {e["status"] for e in st["examples"]} == {"not_applicable"}
    md = r["markdown"]
    assert "0 not yet checked, 3 not subject to the double-check" in md
    actions = md.split("## Recommended actions")[1]
    assert "duty officer" not in actions                              # no 'review unchecked snapshots' action
    assert "(not subject to the double-check)" in md and "(not yet checked)" not in md
    facts = FakeLLM(GOOD_ZH)
    build_report(s, facts, CAMS, "en", now=NOW, mode="llm")
    assert '"violations_not_yet_checked": 0' in facts.calls[0]["messages"][-1]["content"]
    assert '"violations_not_subject_to_double_check": 3' in facts.calls[0]["messages"][-1]["content"]


def test_window_is_capped_at_a_week(store):
    r = build_report(store, None, CAMS, "en", 24 * 31, now=NOW)
    assert r["stats"]["hours"] == 168
    assert r["stats"]["total"] == 13                                  # now includes the 30 h old alert


def test_empty_store(tmp_path):
    s = EventStore(tmp_path / "e.db", tmp_path / "snaps")
    for lang in ("zh", "en"):
        r = build_report(s, None, CAMS, lang, now=NOW)
        assert r["stats"]["total"] == 0 and r["stats"]["busiest_camera"] is None
        assert r["generator"] == "template" and "## " in r["markdown"]


GOOD_ZH = """## 摘要
过去 24 小时共 12 则警报，有 4 则警报经复核判定为误报，已过滤。
## 重点发现
- Gate A 违规 5 则
- 尖峰时段 08:00-09:00
## 建议措施
- 在 Gate A 于 08:00 前进行工具箱会议
- 08:00-09:00 安排主管巡查 Gate A
- 检查 Scaffold North 镜头
"""


def test_llm_draft_is_used_and_converted(store):
    llm = FakeLLM(GOOD_ZH)
    r = build_report(store, llm, CAMS, "zh", now=NOW, mode="llm")
    assert r["generator"] == "llm", r["note"]
    call = llm.calls[0]
    assert call["temperature"] == 0.3 and call["max_tokens"] == 450
    assert '"violations_by_camera"' in call["messages"][-1]["content"]
    assert "\n\n## 重點發現" in r["markdown"] and "建議措施" in r["markdown"]   # simplified -> traditional
    assert "fake-llm" in r["markdown"]


@pytest.mark.parametrize("llm", [FakeLLM(error=RuntimeError("offline")), FakeLLM(""), FakeLLM("just one line"),
                                 FakeLLM(GOOD_ZH.replace("12 则", "99 则"))])
def test_llm_failures_fall_back_to_template(store, llm):
    r = build_report(store, llm, CAMS, "zh", now=NOW, mode="llm")
    assert r["generator"] == "template" and r["note"]
    assert r["stats"]["total"] == 12 and "Gate A" in r["markdown"]


def test_unsupported_numbers():
    facts = {"alerts_total": 12, "peak_hour": "14:00-15:00"}
    assert unsupported_numbers("12 alerts, peak 2 pm, 5-minute talk", facts) == []
    assert unsupported_numbers("13 alerts", facts) == ["13"]


class SeqLLM:
    """Returns its replies in order: first the (rejected) full draft, then the action bullets."""
    model = "seq-llm"

    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def chat(self, messages, fmt=None, temperature=0.2, max_tokens=512):
        self.calls.append({"messages": messages, "max_tokens": max_tokens})
        return self.replies.pop(0)


def picks(*items) -> str:
    """The structured reply the actions step asks for: [(issue number, action text)]."""
    return json.dumps({"actions": [{"issue": i, "action": a} for i, a in items]}, ensure_ascii=False)


def issues_of(store, lang="en"):
    stats = compute_stats(list(store.between(NOW - 24 * 3600, NOW)), CAMS, NOW - 24 * 3600, NOW)
    return action_issues(stats, lang)


def test_rejected_draft_falls_back_to_llm_actions_with_template_numbers(store):
    actions = picks((0, "於尖峰前進行工具箱會議"), (1, "尖峰時段安排主管巡查"), (2, "檢查鏡頭角度"))
    llm = SeqLLM(GOOD_ZH.replace("12 则", "99 则"), actions)
    r = build_report(store, llm, CAMS, "zh", now=NOW, mode="llm", actions="free")
    assert r["generator"] == "llm+template", r["note"]
    first = issues_of(store, "zh")[0]
    assert f"**{first['camera']}**・{first['issue']}：於尖峰前進行工具箱會議" in r["markdown"]
    assert "99" not in r["markdown"]                       # the invented number never reaches the report
    assert '"violations_by_camera"' not in llm.calls[1]["messages"][-1]["content"]   # no counts given for actions
    assert "seq-llm" in r["markdown"]


def test_an_action_with_an_invented_number_gets_the_template_text(store):
    llm = SeqLLM("just one line", picks((0, "Send 12 people there"), (1, "Supervisor walk"), (2, "Check the view")))
    r = build_report(store, llm, CAMS, "en", now=NOW, mode="llm", actions="free")
    assert r["generator"] == "llm+template" and "12 people" not in r["markdown"]
    assert "Supervisor walk" in r["markdown"] and "number not in the stats" in r["note"]


def test_all_three_actions_straying_falls_back_to_the_template(store):
    llm = SeqLLM(picks((0, "Send 12 people"), (1, "Send 13 people"), (2, "Send 14 people")))
    assert build_report(store, llm, CAMS, "en", now=NOW, actions="free")["generator"] == "template"


def test_llm_actions_that_are_not_json_are_rejected(store):
    llm = SeqLLM("- Toolbox talk at Gate A\n- b\n- c")
    assert build_report(store, llm, CAMS, "en", now=NOW, actions="free")["generator"] == "template"


def test_an_action_cannot_name_another_camera(store):
    issues = issues_of(store)
    other = next(x["camera"] for x in issues if x["camera"] != issues[0]["camera"])
    llm = SeqLLM(picks((0, f"Move the spare hard hats to {other}"), (1, "Supervisor walk"), (2, "Check the view")))
    r = build_report(store, llm, CAMS, "en", now=NOW, actions="free")
    assert f"Move the spare hard hats to {other}" not in r["markdown"] and "another camera" in r["note"]


def test_an_action_about_another_kind_of_problem_gets_the_template_text(store):
    issues = issues_of(store)
    k = next(i for i, x in enumerate(issues) if x["kind"] not in ("hard_hat", "false_alarm"))
    rest = [i for i in range(len(issues)) if i != k][:2]
    llm = SeqLLM(picks((k, "Make everyone wear hard hats"), (rest[0], "Supervisor walk"), (rest[1], "Check the view")))
    r = build_report(store, llm, CAMS, "en", now=NOW, actions="free")
    assert "Make everyone wear hard hats" not in r["markdown"] and "another kind of problem" in r["note"]


def test_the_same_issue_twice_is_rejected(store):
    llm = SeqLLM(picks((0, "a"), (0, "b"), (1, "c")))
    assert build_report(store, llm, CAMS, "en", now=NOW, actions="free")["generator"] == "template"


def test_free_text_actions_name_camera_and_issue(store):
    llm = SeqLLM(picks((0, "Toolbox talk before the peak hour"), (1, "Supervisor walk"), (2, "Check the view")))
    r = build_report(store, llm, CAMS, "en", now=NOW, actions="free")
    assert r["generator"] == "llm+template" and len(llm.calls) == 1
    first = issues_of(store)[0]
    assert f"**{first['camera']}** · {first['issue']}: Toolbox talk before the peak hour" in r["markdown"]
    assert "| Gate A |" in r["markdown"]


def test_chinese_actions_use_taiwan_terms(store):
    llm = SeqLLM(picks((0, "检查摄像头角度，减少假警报"), (1, "b"), (2, "c")))
    r = build_report(store, llm, CAMS, "zh", now=NOW, actions="free")
    assert "攝影機" in r["markdown"] and "誤報" in r["markdown"] and "攝像頭" not in r["markdown"]



def plan(*items) -> str:
    return json.dumps({"actions": [{"issue": i, "fix": f} for i, f in items]})


def test_default_actions_are_vetted_fixes_the_llm_picks(store):
    from sayguard.report import TEXT
    llm = SeqLLM(plan((0, 2), (1, 0), (2, 1)))
    r = build_report(store, llm, CAMS, "en", now=NOW)
    assert r["generator"] == "llm+template" and len(llm.calls) == 1
    first = issues_of(store)[0]
    fix = TEXT["en"]["menu"][first["kind"]][2].format(peak=compute_stats(
        list(store.between(NOW - 24 * 3600, NOW)), CAMS, NOW - 24 * 3600, NOW)["peak_hour"])
    assert f"**{first['camera']}** · {first['issue']}: {fix}" in r["markdown"]


def test_a_plan_with_a_repeated_or_unknown_issue_falls_back_to_the_template(store):
    assert build_report(store, SeqLLM(plan((0, 0), (0, 1), (1, 2))), CAMS, "en", now=NOW)["generator"] == "template"
    assert build_report(store, SeqLLM(plan((0, 0), (1, 5), (2, 1))), CAMS, "en", now=NOW)["generator"] == "template"
    assert build_report(store, SeqLLM("not json"), CAMS, "en", now=NOW)["generator"] == "template"


@pytest.mark.parametrize("bad", ['{"actions": "three actions"}', '{"actions": [1, 2, 3]}', '{"actions": {"a": 1}}'])
def test_a_plan_that_is_not_a_list_of_objects_falls_back_to_the_template(store, bad):
    # a backend that ignores the JSON schema used to raise AttributeError/TypeError -> HTTP 500
    assert build_report(store, SeqLLM(bad), CAMS, "en", now=NOW)["generator"] == "template"


# ------------------------------------------------------------------ B7 (#34): the System section
def sys_event(i: int, cam: str, rule_id: str, ts: float, extra: dict) -> Event:
    online = rule_id == CAMERA_ONLINE
    name = next((c["name"] for c in CAMS if c["id"] == cam), cam)
    return Event(id=f"s{i:02d}", ts=ts, cam_id=cam, cam_name=name, zone="", rule_id=rule_id,
                 rule_name="攝影機連線恢復" if online else "攝影機斷線警報",
                 rule_type="camera_online" if online else "camera_offline", severity="low" if online else "high",
                 message="攝影機恢復畫面" if online else "攝影機超過 10 秒沒有畫面", extra=extra)


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_camera_outages_are_listed_under_system_not_as_violations(tmp_path, lang):
    """Acceptance 2: 3 violations and 2 system events.  The outage is in the System section, and nowhere in
    the violation numbers, the ranking or the sections before."""
    s = EventStore(tmp_path / "e.db", tmp_path / "snaps")
    for i, (cam, rule, ver, h, m) in enumerate(ROWS[:3]):            # Gate A: 2 confirmed, 1 not yet checked
        s.add(_event(i, cam, rule, ver, at(h, m)))
    s.add(sys_event(1, "cam03", CAMERA_OFFLINE, at(9, 0), {"reason": "lost"}))
    s.add(sys_event(2, "cam03", CAMERA_ONLINE, at(9, 2) + 12, {}))
    r = build_report(s, None, CAMS, lang, 24.0, now=NOW)
    st = r["stats"]
    assert (st["total"], st["violations"], st["confirmed"], st["unchecked"]) == (3, 3, 2, 1)
    assert st["by_camera"] == {"Gate A": 3} and st["by_rule"] == {"Hard hat required on site": 3}
    assert st["cameras_with_violations"] == 1
    assert st["system"]["events"] == 2 and st["system"]["camera_offline"] == 1 and st["system"]["still_offline"] == []
    head, word = ("## 系統", "斷線") if lang == "zh" else ("## System", "offline")
    before, system = r["markdown"].split(head)
    assert "Scaffold North" not in before and word not in before
    system = system.split("---")[0]
    if lang == "zh":
        assert "- 攝影機斷線 1 次：Scaffold North 1 次。" in system
        assert "- `10/18 09:00` Scaffold North 斷線（畫面中斷），`10/18 09:02` 恢復，離線 2 分 12 秒" in system
    else:
        assert "- Cameras went offline 1 time: Scaffold North 1." in system
        assert "- `10/18 09:00` Scaffold North went offline (stream lost), back at `10/18 09:02` after 2 min 12 s" in system


def test_an_outage_still_open_and_one_begun_before_the_window(tmp_path):
    s = EventStore(tmp_path / "e.db", tmp_path / "snaps")
    s.add(sys_event(1, "cam01", CAMERA_OFFLINE, NOW - 30 * 3600, {"reason": "cannot_open"}))    # before the window
    s.add(sys_event(2, "cam01", CAMERA_ONLINE, at(8, 0), {}))
    s.add(sys_event(3, "cam10", CAMERA_OFFLINE, at(17, 0), {"reason": "cannot_open"}))
    r = build_report(s, None, CAMS, "zh", 24.0, now=NOW)
    sysst = r["stats"]["system"]
    assert sysst["still_offline"] == ["Site Office"] and sysst["camera_offline"] == 1 and sysst["events"] == 2
    md = r["markdown"].split("## 系統")[1]
    assert "- 報告產生時仍斷線：Site Office（10/18 17:00 起）。" in md
    assert "離線時間從記錄斷線算到記錄恢復" in md
    assert "- `10/18 08:00` Gate A 恢復連線，離線 20 小時 0 分（斷線始於報告期間之前）" in md
    assert "- `10/18 17:00` Site Office 斷線（無法連線），報告產生時仍未恢復" in md
    assert r["stats"]["total"] == 0 and "沒有需要處理的違規" in r["markdown"]


def test_an_outage_of_a_camera_removed_since_is_not_back_and_has_no_duration(tmp_path):
    """Lead (#34): a camera deleted (B4) while it was down never gets its online event.  The report says it
    did not come back, gives no duration up to now, and does not call it still offline."""
    s = EventStore(tmp_path / "e.db", tmp_path / "snaps")
    s.add(Event(id="s01", ts=at(10, 0), cam_id="cam09", cam_name="Old Yard", zone="", rule_id=CAMERA_OFFLINE,
                rule_name="攝影機斷線警報", rule_type="camera_offline", severity="high", message="m",
                extra={"reason": "lost"}))
    r = build_report(s, None, CAMS, "en", 24.0, now=NOW)
    sysst = r["stats"]["system"]
    assert sysst["still_offline"] == [] and sysst["items"][0]["removed"] is True and sysst["items"][0]["offline_s"] is None
    system = r["markdown"].split("## System")[1]
    assert "- `10/18 10:00` Old Yard went offline (stream lost) and never came back (the camera was removed since)" in system
    assert "Still offline" not in system


def test_a_camera_down_since_before_the_window_is_still_listed(tmp_path):
    """Review round 1: a camera offline for 30 h had no event in a 24 h report, which then said there were no
    system events at all.  Whether it is down now is read from the events table (EventStore.offline_since)."""
    s = EventStore(tmp_path / "e.db", tmp_path / "snaps")
    s.add(sys_event(1, "cam03", CAMERA_OFFLINE, NOW - 30 * 3600, {"reason": "lost"}))
    r = build_report(s, None, CAMS, "en", 24.0, now=NOW)
    sysst = r["stats"]["system"]
    assert sysst["events"] == 0 and sysst["still_offline"] == ["Scaffold North"]
    system = r["markdown"].split("## System")[1]
    assert "- No system events in the last 24 hours." in system
    assert "- Still offline when this report was made: Scaffold North (since 10/17 12:00)." in system


def test_two_offline_rows_in_a_row_from_the_pr5_draft_are_one_outage(tmp_path):
    """Review round 2: the PR #5 draft could leave offline, offline, online for one camera (the store refuses a
    second offline now).  The report listed one outage as back and another as never back."""
    import sqlite3
    db = tmp_path / "e.db"
    s = EventStore(db, tmp_path / "snaps")
    con = sqlite3.connect(db)
    for i, (rid, ts) in enumerate([(CAMERA_OFFLINE, at(11, 0)), (CAMERA_OFFLINE, at(11, 5)), (CAMERA_ONLINE, at(11, 19))]):
        con.execute("INSERT INTO events (id, ts, cam_id, cam_name, zone, rule_id, rule_name, rule_type, severity, message, "
                    "extra, kind, seq) VALUES (?, ?, 'cam01', 'Gate A', '', ?, 'r', 't', 'high', 'm', '{}', 'system', ?)",
                    (f"s{i}", ts, rid, i + 1))
    con.commit()
    con.close()
    sysst = build_report(EventStore(db, tmp_path / "snaps"), None, CAMS, "en", 24.0, now=NOW)["stats"]["system"]
    assert [(it["start"], it["end"]) for it in sysst["items"]] == [(at(11, 0), at(11, 19))]
    assert sysst["camera_offline"] == 1 and sysst["still_offline"] == []


@pytest.mark.parametrize("lang, text", [("zh", "恢復連線（斷線始於報告期間之前，離線多久不明）"),
                                        ("en", "came back online (it went offline before this report's period; "
                                               "for how long is not known)")])
def test_an_online_event_from_the_pr5_draft_without_offline_s_has_no_duration(tmp_path, lang, text):
    """Review round 9: an online event the PR #5 draft wrote has no extra.offline_s.  When its offline event is
    before the report's period, the report said "back after 0 s"."""
    import sqlite3
    db = tmp_path / "e.db"
    EventStore(db, tmp_path / "snaps")
    con = sqlite3.connect(db)
    for i, (rid, ts) in enumerate([(CAMERA_OFFLINE, NOW - 30 * 3600), (CAMERA_ONLINE, at(9, 0))]):
        con.execute("INSERT INTO events (id, ts, cam_id, cam_name, zone, rule_id, rule_name, rule_type, severity, message, "
                    "extra, kind, seq) VALUES (?, ?, 'cam01', 'Gate A', '', ?, 'r', 't', 'high', 'm', '{}', 'system', ?)",
                    (f"s{i}", ts, rid, i + 1))
    con.commit()
    con.close()
    md = build_report(EventStore(db, tmp_path / "snaps"), None, CAMS, lang, 24.0, now=NOW)["markdown"]
    section = md.split("## 系統" if lang == "zh" else "## System")[1]
    assert f"Gate A {text}" in section
    assert "離線 0 秒" not in section and "after 0 s" not in section


def test_two_cameras_with_one_name_are_never_merged(tmp_path):
    """Review round 3: counts and "since" times were keyed by the name, so two cameras both named Gate A became
    one."""
    cams = [{"id": "cam01", "name": "Gate A"}, {"id": "cam02", "name": "Gate A"}, {"id": "cam03", "name": "Yard"}]
    s = EventStore(tmp_path / "e.db", tmp_path / "snaps")
    s.add(sys_event(1, "cam01", CAMERA_OFFLINE, at(9, 0), {"reason": "lost"}))
    s.add(sys_event(2, "cam02", CAMERA_OFFLINE, at(10, 0), {"reason": "lost"}))
    sysst = build_report(s, None, cams, "en", 24.0, now=NOW)["stats"]["system"]
    assert sysst["offline_by_camera"] == {"Gate A (cam01)": 1, "Gate A (cam02)": 1}
    assert sysst["still_offline_since"] == {"Gate A (cam01)": at(9, 0), "Gate A (cam02)": at(10, 0)}


def test_outages_pair_in_the_order_they_were_written(tmp_path):
    """Outages are paired in the order the events were written (seq), not by ts: a wall-clock step back (a
    time sync) can date an offline event a moment before the online event of the outage before."""
    s = EventStore(tmp_path / "e.db", tmp_path / "snaps")
    s.add(sys_event(1, "cam01", CAMERA_OFFLINE, at(9, 0), {"reason": "lost"}))
    s.add(sys_event(2, "cam01", CAMERA_ONLINE, at(9, 5), {}))
    s.add(sys_event(3, "cam01", CAMERA_OFFLINE, at(9, 5) - 0.3, {"reason": "lost"}))
    s.add(sys_event(4, "cam01", CAMERA_ONLINE, at(9, 20), {}))
    items = build_report(s, None, CAMS, "en", 24.0, now=NOW)["stats"]["system"]["items"]
    assert [(it["start"], it["end"]) for it in items] == [(at(9, 0), at(9, 5)), (at(9, 5) - 0.3, at(9, 20))]
    assert items[1]["offline_s"] == pytest.approx(15 * 60 + 0.3, abs=0.1)


def test_no_system_events_and_a_long_list(tmp_path):
    s = EventStore(tmp_path / "e.db", tmp_path / "snaps")
    assert "## System\n- No system events in the last 24 hours." in build_report(s, None, CAMS, "en", now=NOW)["markdown"]
    for i in range(12):
        s.add(sys_event(2 * i, "cam01", CAMERA_OFFLINE, at(6, 0) + 600 * i, {"reason": "lost"}))
        s.add(sys_event(2 * i + 1, "cam01", CAMERA_ONLINE, at(6, 0) + 600 * i + 60, {}))
    r = build_report(s, None, CAMS, "en", now=NOW)
    system = r["markdown"].split("## System")[1]
    assert len(r["stats"]["system"]["items"]) == 10 and "- 2 earlier outages or other system events are not listed." in system
    assert "Cameras went offline 12 times: Gate A 12." in system and "`10/18 06:00`" not in system
