"""Spoken-rule parsing against the demo site's cameras and zones.

Without an LLM the deterministic extractor must handle the phrasings a site
manager actually uses (Mandarin, simplified Chinese, English, Chinese numerals
and decimals, English number words and time ranges).  With an LLM, anything the
sentence states explicitly must override the model, and any LLM failure must
fall back to the extractor instead of losing the rule.  A draft whose scope
selects no camera is flagged as a problem so it cannot be activated silently.
"""
from __future__ import annotations

import json

import pytest
import yaml

from sayguard.config import DEFAULT_CONFIG
from sayguard.rules import parser
from sayguard.rules.parser import parse


@pytest.fixture(scope="module")
def site() -> tuple[list[dict], dict[str, dict]]:
    cfg = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    return cfg["cameras"], cfg["zones"]


NIGHT = {"start": "22:00", "end": "06:00"}

CASES = [
    ("B區超過3個人就提醒我",
     dict(type="person_count_over", zones=["zone_b"], cameras=["*"], threshold=3, object=None,
          time_window=None, severity="medium")),
    ("倉庫裡有人靠近堆高機3公尺內要立刻警告",
     dict(type="object_near_person", object="forklift", threshold=3, zones=["warehouse"], severity="high")),
    ("晚上10點後入口不能有人",
     dict(type="person_present", zones=["entrance"], time_window=NIGHT, min_duration_s=1.0, severity="medium")),
    ("A區沒戴安全帽超過5秒就警告",
     dict(type="no_helmet", zones=["zone_a"], min_duration_s=5, severity="high", time_window=None)),
    ("Alert me if anyone in Zone A has no hard hat for more than 3 seconds",
     dict(type="no_helmet", zones=["zone_a"], cameras=["*"], min_duration_s=3)),
    ("Warn immediately if a person is within 2 meters of a forklift in the warehouse",
     dict(type="object_near_person", object="forklift", threshold=2, zones=["warehouse"], severity="high")),
    ("如果3號攝影機看到梯子就通知我",
     dict(type="object_present", object="ladder", cameras=["cam03"], zones=[], min_duration_s=1.0)),
    ("辦公室超過五個人要提醒",
     dict(type="person_count_over", threshold=5, zones=["office"])),
    ("22點到6點倉庫禁止進入",
     dict(type="person_present", zones=["warehouse"], time_window=NIGHT)),
    ("仓库里叉车3米内有人要立刻警告",
     dict(type="object_near_person", object="forklift", threshold=3, zones=["warehouse"], severity="high")),
    # time ranges where only one end carries the am/pm (or 早上/晚上) word
    ("早上8點到晚上6點A區要戴安全帽",
     dict(type="no_helmet", zones=["zone_a"], time_window={"start": "08:00", "end": "18:00"})),
    ("Alert if anyone enters the warehouse from 8am to 5pm",
     dict(type="person_present", zones=["warehouse"], time_window={"start": "08:00", "end": "17:00"})),
    ("下午1點到5點工作坊禁止進入",
     dict(type="person_present", zones=["workshop"], time_window={"start": "13:00", "end": "17:00"})),
    ("晚上12點後辦公室不能有人",
     dict(type="person_present", zones=["office"], time_window={"start": "00:00", "end": "06:00"})),
    ("camera 8 sees more than 4 people",
     dict(type="person_count_over", threshold=4, cameras=["cam08"])),
    ("Loading Dock 有人進入就記錄",
     dict(type="person_present", cameras=["cam08"], severity="low")),
    # Chinese decimals and "...and a half" distances
    ("倉庫裡有人靠近堆高機一點五公尺內要立刻警告",
     dict(type="object_near_person", object="forklift", threshold=1.5, zones=["warehouse"], severity="high")),
    ("堆高機1點5米內有人要警告",
     dict(type="object_near_person", object="forklift", threshold=1.5)),
    ("堆高機兩公尺半內有人",
     dict(type="object_near_person", object="forklift", threshold=2.5)),
    ("仓库叉车2米半内有人要立刻警告",
     dict(type="object_near_person", object="forklift", threshold=2.5, zones=["warehouse"])),
    ("晚上10點半後入口不能有人",            # 半 after a time is still half past
     dict(type="person_present", zones=["entrance"], time_window={"start": "22:30", "end": "06:00"})),
    # English time ranges
    ("Alert if anyone enters the warehouse between 10pm and 6am",
     dict(type="person_present", zones=["warehouse"], time_window=NIGHT)),
    ("Alert if anyone enters the warehouse between 22:00 and 06:00",
     dict(type="person_present", zones=["warehouse"], time_window=NIGHT)),
    ("Alert if anyone enters the warehouse from 10 p.m. to 6 a.m.",
     dict(type="person_present", zones=["warehouse"], time_window=NIGHT)),
    ("Log anyone in the office after 9 p.m.",
     dict(type="person_present", zones=["office"], time_window={"start": "21:00", "end": "06:00"})),
    # English number words
    ("Warn me if there are more than three people in Zone B",
     dict(type="person_count_over", threshold=3, zones=["zone_b"])),
    ("Warn immediately if anyone is within two metres of a forklift",
     dict(type="object_near_person", object="forklift", threshold=2, cameras=["*"], severity="high")),
    ("Alert if anyone in Zone A has no hard hat for five seconds",
     dict(type="no_helmet", zones=["zone_a"], min_duration_s=5)),
    # durations in minutes
    ("A區沒戴安全帽超過1分鐘就警告",
     dict(type="no_helmet", zones=["zone_a"], min_duration_s=60)),
    ("A區沒戴安全帽超過一分鐘就警告",
     dict(type="no_helmet", zones=["zone_a"], min_duration_s=60)),
    ("Alert if anyone in Zone A has no hard hat for 2 minutes",
     dict(type="no_helmet", zones=["zone_a"], min_duration_s=120)),
    ("Alert if anyone stays in the workshop for two minutes",
     dict(type="person_present", zones=["workshop"], min_duration_s=120)),
]


def assert_rule(rule, expected: dict) -> None:
    got = rule.model_dump()
    for key, want in expected.items():
        assert got[key] == want, f"{key}: got {got[key]!r}, want {want!r}"


@pytest.mark.parametrize("text, expected", CASES, ids=[c[0] for c in CASES])
def test_extractor_only(site, text, expected, monkeypatch):
    from sayguard.detectors import open_vocab
    monkeypatch.setattr(open_vocab, "is_available", lambda: True)     # the object check is not what these cases are about
    cams, zones = site
    res = parse(text, cams, zones, llm=None)
    assert res.parser == "rules", res.problems
    assert res.rule is not None and res.problems == []
    assert res.rule.source_text == text and res.rule.name and res.rule.message
    assert_rule(res.rule, expected)


@pytest.mark.parametrize("text", ["今天天氣很好", "B區超過兩三個人就提醒我", ""])
def test_unparseable_text_fails_cleanly(site, text):
    res = parse(text, *site, llm=None)
    assert res.rule is None and res.parser == "failed" and res.problems


def test_chinese_numerals_are_normalised():
    assert parser._norm("超過十二個人") == "超過12個人"
    assert parser._norm("二十五秒") == "25秒"
    assert parser._norm("兩三個人") == "兩三個人"     # a range, not a number: left alone


@pytest.mark.parametrize("text, want", [
    ("一點五公尺", "1.5公尺"),
    ("1點5米", "1.5米"),
    ("兩點五米內", "2.5米內"),
    ("一點二五公尺", "1.25公尺"),
    ("十二點五公尺", "12.5公尺"),
    ("1点5 m", "1.5 m"),
    ("兩公尺半", "2.5公尺"),
    ("2公尺半", "2.5公尺"),
    ("一米半", "1.5米"),
    ("半公尺內", "0.5公尺內"),
    # times are not distances: 點 stays a time separator, 半 stays "half past"
    ("10點半", "10點半"),
    ("十點半", "10點半"),
    ("10點5分", "10點5分"),
    ("晚上十點五分後", "晚上10點5分後"),
])
def test_chinese_decimal_distances(text, want):
    assert parser._norm(text) == want


@pytest.mark.parametrize("text, want", [
    ("more than three people", "more than 3 people"),
    ("over Twelve workers", "over 12 workers"),
    ("within two metres", "within 2 metres"),
    ("within ten m of", "within 10 m of"),
    ("for five seconds", "for 5 seconds"),
    ("for twenty minutes", "for 20 minutes"),
    # number words not followed by a unit are left alone
    ("no one enters", "no one enters"),
    ("anyone or someone near one of the trucks", "anyone or someone near one of the trucks"),
    ("often tense", "often tense"),
])
def test_english_number_words_before_units(text, want):
    assert parser._norm(text) == want


@pytest.mark.parametrize("text, want", [
    ("between 10pm and 6am", NIGHT),
    ("between 10 PM and 6 AM", NIGHT),
    ("between 22:00 and 06:00", NIGHT),
    ("from 10 p.m. to 6 a.m.", NIGHT),
    ("from 10 p.m to 6 a.m", NIGHT),
    ("between 9 P.M. and 5 A.M.", {"start": "21:00", "end": "05:00"}),
    ("from 8am to 5pm", {"start": "08:00", "end": "17:00"}),
    ("between 1 and 5pm", {"start": "13:00", "end": "17:00"}),
    ("10pm到6am", NIGHT),
    ("after 10 p.m.", NIGHT),
    ("between 3 and 5 people", None),    # no clock word: a count, not a time
    ("10pm and 6am", None),              # "and" separates a range only after "between"
    ("3 amps", None),
])
def test_english_time_ranges(text, want):
    assert parser._time_window(parser._norm(text)) == want


def test_llm_decimal_distance_is_not_overridden(site):
    # the sentence and the LLM agree on 1.5 m; the extractor used to read 5 and override it
    text = "倉庫裡有人靠近堆高機一點五公尺內要立刻警告"
    llm = FakeLLM({"name": "堆高機距離", "type": "object_near_person", "cameras": ["*"], "zones": ["warehouse"],
                   "object": "forklift", "threshold": 1.5, "time_window": None, "min_duration_s": 1,
                   "severity": "high", "message": "有人在堆高機 1.5 公尺內"})
    res = parse(text, *site, llm=llm)
    assert res.parser == "llm+check" and res.notes == [] and res.problems == []
    assert res.rule.threshold == 1.5


# ---- scope that matches no camera ----------------------------------------------------
def test_scope_matching_no_camera_is_a_problem(site):
    res = parse("cam01 B區沒戴安全帽要警告", *site, llm=None)     # cam01 is at the entrance, not zone B
    assert res.rule is not None and res.parser == "rules"
    assert_rule(res.rule, dict(type="no_helmet", cameras=["cam01"], zones=["zone_b"]))
    assert res.problems == ["no camera matches this scope"]


def test_llm_scope_matching_no_camera_is_a_problem(site):
    llm = FakeLLM({"name": "Office crowding", "type": "person_count_over", "cameras": ["Site Office"],
                   "zones": ["warehouse"], "threshold": 5, "severity": "medium", "message": "Too many people"})
    res = parse("Tell me when it gets crowded", *site, llm=llm)
    assert res.parser == "llm+check"
    assert_rule(res.rule, dict(cameras=["cam02"], zones=["warehouse"]))
    assert res.problems == ["no camera matches this scope"]


def test_scope_check_needs_a_camera_list(site):
    _, zones = site
    res = parse("B區超過3個人就提醒我", [], zones, llm=None)      # no cameras configured: nothing to check against
    assert res.rule is not None and res.problems == []
    rule = res.rule.model_copy(update={"zones": ["zone_b"], "zones_exclude": ["zone_b"]})
    assert parser.scope_problems(rule, site[0]) == ["no camera matches this scope"]


# ---- LLM merge path ----------------------------------------------------------------
class FakeLLM:
    def __init__(self, reply: dict | str | Exception):
        self.reply = reply
        self.calls: list[dict] = []

    def chat(self, messages, fmt=None, temperature=0.2, max_tokens=512) -> str:
        self.calls.append({"messages": messages, "fmt": fmt, "temperature": temperature})
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply, ensure_ascii=False)


def test_explicit_evidence_overrides_llm(site):
    text = "倉庫裡有人靠近堆高機3公尺內要立刻警告"
    llm = FakeLLM({"name": "堆高機警示", "type": "object_present", "cameras": ["*"], "zones": ["倉庫"],
                   "object": "堆高機", "threshold": 5, "time_window": None, "min_duration_s": 1,
                   "severity": "medium", "message": "小心堆高機"})
    res = parse(text, *site, llm=llm)
    assert res.parser == "llm+check" and res.problems == []
    assert_rule(res.rule, dict(type="object_near_person", object="forklift", threshold=3, zones=["warehouse"],
                               severity="high", min_duration_s=1, name="堆高機警示", message="有人在堆高機 3 公尺內"))
    for key in ("type", "threshold", "severity"):
        assert any(n.startswith(f"{key}:") for n in res.notes), res.notes
    assert not any(n.startswith("object:") for n in res.notes)   # LLM agreed after zh->en mapping
    call = llm.calls[0]
    assert call["temperature"] == 0.0 and call["fmt"]["type"] == "object"
    assert call["messages"][-1] == {"role": "user", "content": text}


def test_llm_fills_what_the_sentence_leaves_open(site):
    llm = FakeLLM({"name": "Dock crowding", "type": "person_count_over", "cameras": ["Loading Dock"],
                   "zones": [], "threshold": 5, "severity": "medium", "message": "Dock is crowded"})
    res = parse("Tell me when the Loading Dock gets crowded", *site, llm=llm)
    assert res.parser == "llm+check" and res.notes == [] and res.problems == []
    assert_rule(res.rule, dict(type="person_count_over", threshold=5, cameras=["cam08"], min_duration_s=2.0))


@pytest.mark.parametrize("reply", [ConnectionError("ollama down"), TimeoutError(), "not json {", '["a list"]'])
def test_llm_failure_falls_back_to_extractor(site, reply):
    res = parse("B區超過3個人就提醒我", *site, llm=FakeLLM(reply))
    assert res.parser == "rules"
    assert len(res.notes) == 1 and res.notes[0].startswith("LLM unavailable (")
    assert_rule(res.rule, dict(type="person_count_over", threshold=3, zones=["zone_b"]))


def test_invalid_llm_rule_falls_back_to_extractor(site):
    llm = FakeLLM({"name": "B區人數", "type": "person_count_over", "zones": ["zone_b"], "threshold": 3,
                   "severity": "critical", "message": "B區人數超過 3 人"})   # not low|medium|high
    res = parse("B區超過3個人就提醒我", *site, llm=llm)
    assert res.parser == "rules" and res.problems == []
    assert any("not a valid rule" in n for n in res.notes)
    assert_rule(res.rule, dict(type="person_count_over", threshold=3, zones=["zone_b"], severity="medium"))


def test_llm_and_extractor_both_clueless(site):
    res = parse("今天天氣很好", *site, llm=FakeLLM({"name": "x", "type": "weather", "message": "x"}))
    assert res.rule is None and res.parser == "failed"


class _FakeLLM:
    def __init__(self, reply: str):
        self.reply = reply

    def chat(self, *a, **k):
        return self.reply


def test_llm_inventions_are_removed_and_message_matches_rule():
    import json
    from sayguard.rules import parser as P
    cams = [{"id": "cam03", "name": "Scaffold North", "zone": "zone_a"}]
    zones = {"zone_a": {"en": "Zone A", "zh": "A區"}}
    reply = json.dumps({"name": "Zone A no helmet", "type": "no_helmet", "cameras": ["*"], "zones": ["zone_a"],
                        "object": "forklift", "threshold": 3, "time_window": {"start": "00:00", "end": "23:59"},
                        "min_duration_s": 3, "severity": "high", "message": "未戴安全帽"})
    res = P.parse("Alert me if anyone in Zone A has no hard hat for more than 3 seconds", cams, zones, _FakeLLM(reply))
    r = res.rule
    assert r.type == "no_helmet" and r.threshold is None and r.object is None and r.time_window is None
    assert r.message == "No hard hat" and r.name == "Zone A no helmet"


def test_llm_simplified_name_converted_and_wrong_message_replaced():
    import json
    from sayguard.rules import parser as P
    cams = [{"id": "cam07", "name": "Warehouse Aisle", "zone": "warehouse"}]
    zones = {"warehouse": {"en": "Warehouse", "zh": "倉庫"}}
    reply = json.dumps({"name": "仓库叉车距离", "type": "object_near_person", "cameras": ["*"], "zones": ["warehouse"],
                        "object": "forklift", "threshold": 1.5, "time_window": None, "min_duration_s": 1,
                        "severity": "medium", "message": "人數過多"})
    r = P.parse("倉庫有人靠近堆高機一點五公尺內就警告", cams, zones, _FakeLLM(reply)).rule
    assert r.threshold == 1.5 and r.object == "forklift"
    assert "堆高機" in r.message and "1.5" in r.message
    assert "仓" not in r.name and "倉" in r.name


# ---- generic object words and zones this site does not have ---------------------------
def test_generic_robot_word(site, monkeypatch):
    from sayguard.detectors import open_vocab
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)     # the same on a PC with and without PyTorch
    res = parse("倉庫有機器人就提醒我", *site, llm=None)
    assert_rule(res.rule, dict(type="object_present", object="robot", zones=["warehouse"]))
    assert res.rule.message == "偵測到機器人" and res.problems == []
    # the specific robot classes still win over the generic word
    assert parse("倉庫出現人形機器人就提醒我", *site, llm=None).rule.object == "humanoid_robot"


@pytest.mark.parametrize("text, missing", [
    ("C區有人就提醒我", "C區"),
    ("9區超過3個人要警告", "9區"),
    ("Alert me if anyone enters zone D", "zone D"),
])
def test_unknown_zone_is_a_problem(site, text, missing):
    res = parse(text, *site, llm=None)
    assert res.rule is not None and len(res.problems) == 1 and missing in res.problems[0]


@pytest.mark.parametrize("text", [
    "B區有人就提醒我", "這一區有人就提醒我", "A區沒戴安全帽要警告", "整個區域都不能有人",
    # quantifiers, not zone labels
    "有人在任一區停留超過10秒", "任何一區超過5個人就通知我", "某一區有堆高機就警告", "其中一區有人就提醒我",
    "單一區超過3個人要警告",
    # a quantity or an article after a generic "area" / "zone"
    "Notify me if anyone lingers in the dock area 30 seconds or longer",
    "Alert if a worker is in the danger zone 2 m from a forklift",
    "Warn me if anyone enters the area a forklift is working in",
    # a configured zone written with a space or full-width letters
    "A 區沒戴安全帽要警告", "Ｂ區超過3個人就提醒我",
])
def test_known_zones_and_plain_words_are_not_flagged(site, text):
    assert parser.unknown_zones(text, *site) == []


def test_full_width_and_spaced_zone_names_match_the_configured_zone(site):
    assert parse("Ｂ區超過3個人就提醒我", *site, llm=None).rule.zones == ["zone_b"]
    assert parse("A 區沒戴安全帽要警告", *site, llm=None).rule.zones == ["zone_a"]
    assert "Ｃ區" not in parser.unknown_zones("Ｃ區有人就提醒我", *site)        # reported as the ASCII C區
    assert parser.unknown_zones("Ｃ區有人就提醒我", *site) == ["C區"]


# ---- shifts (B12, #39): a spoken 「夜班」 is the site's night-shift window -----------------------
def _shifts():
    from sayguard.shifts import DEFAULT_SHIFTS        # 早班 06-14, 中班 14-22, 夜班 22-06
    return [dict(s) for s in DEFAULT_SHIFTS]


DAY, EVENING = {"start": "06:00", "end": "14:00"}, {"start": "14:00", "end": "22:00"}
SHIFT_CASES = [
    ("夜班進A區沒戴安全帽超過5秒要警報",
     dict(type="no_helmet", zones=["zone_a"], min_duration_s=5, time_window=NIGHT, severity="high")),
    ("夜班進 A 區沒戴安全帽超過 5 秒要警報",
     dict(type="no_helmet", zones=["zone_a"], min_duration_s=5, time_window=NIGHT)),
    ("夜班进A区没戴安全帽超过5秒要警报",
     dict(type="no_helmet", zones=["zone_a"], min_duration_s=5, time_window=NIGHT)),
    ("早班B區超過3個人就提醒我",
     dict(type="person_count_over", zones=["zone_b"], threshold=3, time_window=DAY)),
    ("中班倉庫裡有人靠近堆高機3公尺內要立刻警告",
     dict(type="object_near_person", object="forklift", threshold=3, zones=["warehouse"], time_window=EVENING,
          severity="high")),
    ("夜班辦公室不能有人", dict(type="person_present", zones=["office"], time_window=NIGHT, min_duration_s=1.0)),
    ("Alert me if anyone in Zone A has no hard hat during the night shift",
     dict(type="no_helmet", zones=["zone_a"], time_window=NIGHT)),
    ("Day shift: warn me if more than 4 people are in the warehouse",
     dict(type="person_count_over", zones=["warehouse"], threshold=4, time_window=DAY)),
    ("On the evening shift, alert if a forklift is in Zone B",
     dict(type="object_present", object="forklift", zones=["zone_b"], time_window=EVENING)),
]


@pytest.mark.parametrize("text, expected", SHIFT_CASES, ids=[c[0] for c in SHIFT_CASES])
def test_spoken_shifts_parse_to_their_window(site, text, expected, monkeypatch):
    from sayguard.detectors import open_vocab
    monkeypatch.setattr(open_vocab, "is_available", lambda: True)
    res = parse(text, *site, llm=None, shifts=_shifts())
    assert res.parser == "rules" and res.problems == [], res.problems
    assert_rule(res.rule, expected)


def test_without_shifts_a_shift_name_is_no_time(site):
    """shifts=None is the parser as it was before B12: the word alone gives no window."""
    assert parse("夜班進A區沒戴安全帽超過5秒要警報", *site, llm=None).rule.time_window is None


def test_a_clock_time_the_sentence_states_wins_over_the_shift(site):
    rule = parse("夜班晚上11點到早上5點入口不准有人進入", *site, llm=None, shifts=_shifts()).rule
    assert rule.time_window.model_dump() == {"start": "23:00", "end": "05:00"}


def test_the_sites_own_shift_times_are_used(site):
    custom = [{"id": "night", "name": {"zh": "夜班", "en": "Night shift"}, "start": "23:00", "end": "07:00"}]
    rule = parse("夜班進A區沒戴安全帽要警報", *site, llm=None, shifts=custom).rule
    assert rule.time_window.model_dump() == {"start": "23:00", "end": "07:00"}


def test_the_longer_of_two_overlapping_shift_names_wins(site):
    # PUT /api/shifts refuses two such new names, but a hand-written local.yaml may hold them (only its format is checked)
    two = _shifts() + [{"id": "late", "name": {"zh": "大夜班", "en": "Graveyard shift"}, "start": "00:00", "end": "08:00"}]
    assert parse("大夜班A區有人就通知", *site, llm=None, shifts=two).rule.time_window.model_dump() == \
        {"start": "00:00", "end": "08:00"}
    assert parse("夜班A區有人就通知", *site, llm=None, shifts=two).rule.time_window.model_dump() == NIGHT


def test_an_english_shift_name_matches_whole_words_only(site):
    text = "Alert if anyone in Zone A has no hard hat on the Monday shift"
    res = parse(text, *site, llm=None, shifts=_shifts())
    assert res.rule.time_window is None and res.problems == []
    res = parse(text.replace("Monday", "day"), *site, llm=None, shifts=_shifts())
    assert res.rule.time_window.model_dump() == DAY and res.problems == []
    assert parse("Alert if anyone in Zone A has no hard hat during night shifts", *site, llm=None,
                 shifts=_shifts()).rule.time_window.model_dump() == NIGHT                    # plural


# round 1 of the review: a shift word the site does not have, or a shift used as the edge of a time, is a problem the
# owner sees on the card; it never becomes the nearest configured shift's window (or the opposite of what was said)
@pytest.mark.parametrize("text, words", [
    ("小夜班A區有人就通知", "這個場地沒有「小夜班」這個班別"),
    ("大夜班A區有人就通知", "這個場地沒有「大夜班」這個班別"),
    ("白班A區沒戴安全帽要警告", "這個場地沒有「白班」這個班別"),
    ("夜班結束後A區不能有人", "「夜班結束後」不是一個時段"),
    ("夜班前A區不能有人", "「夜班前」不是一個時段"),
    ("下夜班後入口不能有人", "「下夜班後」不是一個時段"),
    ("Alert if anyone has no hard hat on the graveyard shift", "no shift called 'graveyard shift'"),
    ("Alert if anyone in Zone A has no hard hat after the night shift", "'after the night shift' is not a time window"),
    ("Alert if anyone in Zone A has no hard hat when the night shift ends", "'night shift ends' is not a time window"),
    # round 2: a shift left out is the opposite window
    ("除了夜班以外A區不能有人", "「除了夜班以外」是把一個班別排除"),
    ("夜班以外A區不能有人", "「夜班以外」是把一個班別排除"),
    ("非夜班時間A區不能有人", "「非夜班」是把一個班別排除"),
    ("不是夜班的時候A區不能有人", "「不是夜班」是把一個班別排除"),
    ("夜班不用管，其他時間A區不能有人", "「夜班不用管」是把一個班別排除"),
    ("Alert if anyone in Zone A has no hard hat except on the night shift", "'except on the night shift' leaves a shift out"),
    ("Alert if anyone in Zone A has no hard hat, but not on the night shift", "'but not on the night shift' leaves a shift out"),
    # round 2: two shifts are two windows, and a rule has one
    ("早班和中班A區不能有人", "這句講了不只一個班別（早班、中班）"),
    ("早班、中班都要提醒：B區超過3個人", "這句講了不只一個班別（早班、中班）"),
    ("夜班到早班A區不能有人", "這句講了不只一個班別（夜班、早班）"),
    ("Alert if anyone in Zone A has no hard hat on the day shift or the night shift", "more than one shift (Day shift, Night shift)"),
    ("Alert if anyone in Zone A has no hard hat on the day and evening shifts", "more than one shift (day and evening shifts)"),
    # round 3: a weekday shift is a shift this site does not have (rules have no weekdays), reported whole
    ("週日班A區有人就通知", "這個場地沒有「週日班」這個班別"),
    # round 4: "after the shift" in other words
    ("早班下班後A區不能有人", "「早班下班後」不是一個時段"),
    ("夜班下班以後A區有人就通知", "「夜班下班以後」不是一個時段"),
    ("早班收工後A區不能有人", "「早班收工後」不是一個時段"),
    ("早班一結束A區就不能有人", "「早班一結束」不是一個時段"),
    ("等早班走了A區就不能有人", "「早班走了」不是一個時段"),
    ("Alert if anyone in Zone A has no hard hat once the day shift is over", "'day shift is over' is not a time window"),
    ("Alert if anyone in Zone A has no hard hat when day shift finishes", "'day shift finishes' is not a time window"),
    ("Alert if anyone in Zone A has no hard hat when the day shift has gone home", "'day shift has gone' is not a time"),
    # round 4: two shifts in one word
    ("日夜班A區都要戴安全帽，沒戴就警告", "這句講了不只一個班別（日夜班）"),
    ("早中班A區沒戴安全帽要警告", "這句講了不只一個班別（早中班）"),
    ("早、中班A區沒戴安全帽要警告", "這句講了不只一個班別（早、中班）"),
    ("中夜班A區沒戴安全帽要警告", "這句講了不只一個班別（中夜班）"),
    # round 4: a shift left out by 沒有 / "no"
    ("沒有夜班的時候A區不能有人", "「沒有夜班」是把一個班別排除"),
    ("Alert if anyone in Zone A has no hard hat when there is no night shift", "'no night shift' leaves a shift out"),
    # round 5: who gets the alert cannot be chosen yet, and the words may mean the hours: the owner picks on the card
    ("A區有人沒戴安全帽要通知夜班", "「通知夜班」：規則還不能指定誰收警報"),
    ("A區有人沒戴安全帽要通知夜班主管", "「通知夜班」：規則還不能指定誰收警報"),
    ("A區有人沒戴安全帽就通知夜班的人", "「通知夜班」：規則還不能指定誰收警報"),
    ("A區有人沒戴安全帽要告訴夜班", "「告訴夜班」：規則還不能指定誰收警報"),
    ("提醒夜班A區不能有人", "「提醒夜班」：規則還不能指定誰收警報"),
    ("Alert the night shift if anyone in Zone A has no hard hat", "'Alert the night shift': a rule cannot choose who"),
    ("If anyone in Zone A has no hard hat, tell the night shift", "'tell the night shift': a rule cannot choose who"),
    ("Notify the night shift when anyone in Zone A has no hard hat", "'Notify the night shift': a rule cannot choose"),
    # round 5: more ways to name a shift this site does not have
    ("大夜A區不能有人", "這個場地沒有「大夜」這個班別"),
    ("小夜時段A區不能有人", "這個場地沒有「小夜」這個班別"),
    ("上大夜的時候A區沒戴安全帽要警告", "這個場地沒有「大夜」這個班別"),
    ("白天班A區沒戴安全帽要警告", "這個場地沒有「白天班」這個班別"),
    ("日間班A區沒戴安全帽要警告", "這個場地沒有「日間班」這個班別"),
    ("Alert if anyone in Zone A has no hard hat on the 3rd shift", "no shift called '3rd shift'"),
    ("Alert if anyone in Zone A has no hard hat on nights", "no shift called 'on nights'"),
    # round 7: more shift words this site lacks, also around a configured name (深夜班 holds 夜班)
    ("深夜班A區不能有人", "這個場地沒有「深夜班」這個班別"),
    ("午夜班A區不能有人", "這個場地沒有「午夜班」這個班別"),
    ("半夜班A區不能有人", "這個場地沒有「半夜班」這個班別"),
    ("下午班A區沒戴安全帽要警告", "這個場地沒有「下午班」這個班別"),
    ("上午班A區沒戴安全帽要警告", "這個場地沒有「上午班」這個班別"),
    ("甲班A區沒戴安全帽要警告", "這個場地沒有「甲班」這個班別"),
    ("第三班A區沒戴安全帽要警告", "這個場地沒有「第三班」這個班別"),
    ("Alert if anyone in Zone A has no hard hat on the late night shift", "no shift called 'late night shift'"),
    ("Alert if anyone in Zone A has no hard hat on the overnight shift", "no shift called 'overnight shift'"),
    ("Alert if anyone in Zone A has no hard hat on the PM shift", "no shift called 'PM shift'"),
    # round 8: more ways to leave a shift out (they gave the night shift's hours, the opposite of what was said)
    ("夜班時段以外A區不能有人", "是把一個班別排除"),
    ("夜班時間以外A區不能有人", "是把一個班別排除"),
    ("夜班的時候以外A區不能有人", "是把一個班別排除"),
    ("夜班不用，A區有人沒戴安全帽要警告", "是把一個班別排除"),
    ("夜班不需要，A區有人沒戴安全帽要警告", "是把一個班別排除"),
    ("A區有人沒戴安全帽要警告，夜班就不用了", "是把一個班別排除"),
    ("Alert if anyone in Zone A has no hard hat, unless it's the night shift", "leaves a shift out"),
    ("Alert if anyone in Zone A has no hard hat unless during the night shift", "leaves a shift out"),
    # round 10: the catch-all (SHIFT_CUE_*): leaving out or an edge in other words, never the shift's own window
    ("A區沒戴安全帽要警告，夜班例外", "是把一個班別排除"),
    ("A區沒戴安全帽要警告，夜班就算了", "是把一個班別排除"),
    ("A區夜班免戴安全帽", "是把一個班別排除"),
    ("A區夜班可以不戴安全帽", "是把一個班別排除"),
    ("A區夜班不必戴安全帽", "是把一個班別排除"),
    ("A區夜班不需要戴安全帽", "是把一個班別排除"),
    ("夜班不用戴安全帽的人在A區要警告", "是把一個班別排除"),    # round 8 had this as a night rule: it reads as exempt
    ("早班上班前A區不能有人", "不是一個時段"),
    ("早班開工前A區不能有人", "不是一個時段"),
    ("夜班還沒開始A區不能有人", "不是一個時段"),
    ("早班過後A區不能有人", "不是一個時段"),
    ("早班完畢後A區不能有人", "不是一個時段"),
    ("夜班收班後A區不能有人", "不是一個時段"),
    ("早班時間外A區不能有人", "是把一個班別排除"),
    ("夜班快結束時A區有人就通知", "不是一個時段"),
    ("夜班最後一小時A區有人就通知", "不是一個時段"),
    ("Alert if anyone in Zone A has no hard hat, the night shift is exempt", "leaves a shift out"),
    ("Alert if anyone in Zone A has no hard hat but skip the night shift", "leaves a shift out"),
    ("Alert if anyone in Zone A has no hard hat, ignore the night shift", "leaves a shift out"),
    ("Hard hats are not required in Zone A on the night shift", "leaves a shift out"),
    ("Alert if anyone in Zone A has no hard hat while the day shift is off", "is not a time window"),
    ("Alert if anyone in Zone A has no hard hat when the night shift is not working", "is not a time window"),
    ("Alert if anyone in Zone A has no hard hat once the night shift clocks off", "is not a time window"),
    ("Alert if anyone in Zone A has no hard hat at the end of the night shift", "is not a time window"),
    ("Alert if anyone in Zone A has no hard hat in the last hour of the night shift", "is not a time window"),
    # round 11: a clock time outside the shift the sentence names, and a shift joined to another time word
    ("夜班10點以後A區有人就通知", "說的時間不在這個班別裡"),
    ("中班5點以後A區不能有人", "說的時間不在這個班別裡"),
    ("夜班11點到5點A區不能有人", "說的時間不在這個班別裡"),
    ("Alert me after 10 on the night shift if anyone enters Zone A", "the time is not inside that shift"),
    ("白天和夜班A區都不能有人", "講了不只一個時段"),
    ("下班後和夜班A區都不能有人", "講了不只一個時段"),
    ("Alert if anyone enters Zone A on the night shift and at weekends", "names more than one time"),
    # round 14: an end time or a part of the shift is no whole shift (round 3 had 後段 / 後半段 as the night shift)
    ("夜班凌晨2點以前A區不能有人", "不是一個時段"),
    ("夜班到凌晨2點A區不能有人", "不是一個時段"),
    ("早班10點以前A區不能有人", "不是一個時段"),
    ("夜班後段A區有人就通知", "不是一個時段"),
    ("夜班後半段A區有人就通知", "不是一個時段"),
    ("夜班前半段A區有人就通知", "不是一個時段"),
    ("夜班頭兩小時A區有人就通知", "不是一個時段"),
    ("Alert if anyone enters Zone A on the night shift before 2 am", "is not a time window"),
    ("Alert if anyone enters Zone A on the night shift until 2 am", "is not a time window"),
    ("Alert if anyone enters Zone A on the day shift until noon", "is not a time window"),
    ("Until 2 am on the night shift, alert if anyone enters Zone A", "is not a time window"),
    # round 16: a clock time does not hide a shift left out (it would cover that shift), nor any shift problem when
    # the hour could be morning or evening
    ("22點到6點夜班以外A區不能有人", "是把一個班別排除"),
    ("晚上8點以後A區不能有人，夜班除外", "是把一個班別排除"),
    ("除了夜班以外，晚上8點以後A區不能有人", "是把一個班別排除"),
    ("Alert if anyone enters Zone A after 8 pm, except on the night shift", "leaves a shift out"),
    ("早班和中班10點以後A區不能有人", "不只一個班別"),
    # round 15: more wordings of the same kinds
    ("A區有人沒戴安全帽要警告，夜班不適用", "是把一個班別排除"),
    ("夜班外的時間A區不能有人", "是把一個班別排除"),
    ("A區夜班外不能有人", "是把一個班別排除"),
    ("夜班交接時A區不能有人", "不是一個時段"),
    ("夜班下半段A區有人就通知", "不是一個時段"),
    ("夜班中段A區有人就通知", "不是一個時段"),
    ("夜班尾聲A區有人就通知", "不是一個時段"),
    ("Alert if anyone enters Zone A when it isn't the night shift", "leaves a shift out"),
    ("Alert if anyone enters Zone A when we aren't on the night shift", "leaves a shift out"),
    ("Alert if anyone enters Zone A, but never on the night shift", "leaves a shift out"),
    ("Alert if anyone in Zone A has no hard hat, night shift excluded", "leaves a shift out"),
    ("The night shift doesn't need hard hats in Zone A", "leaves a shift out"),
    ("Alert if anyone enters Zone A prior to the night shift", "is not a time window"),
    ("Alert if anyone enters Zone A during the second half of the night shift", "is not a time window"),
    ("Alert if anyone enters Zone A in the night shift's last hour", "is not a time window"),
    # round 13: a shift word the site does not have, not two shifts
    ("白日班A區不能有人", "這個場地沒有「白日班」這個班別"),
])
def test_a_shift_that_cannot_be_used_is_a_problem(site, text, words):
    res = parse(text, *site, llm=None, shifts=_shifts())
    assert res.rule is not None and res.rule.time_window is None
    assert any(words in p for p in res.problems), res.problems
    assert res.time_problems and set(res.time_problems) <= set(res.problems)     # settled by a time picked on the card


@pytest.mark.parametrize("text, window", [
    ("夜班後門有人就通知", NIGHT),               # 後門 is a door, not "after the night shift"
    ("今晚夜班A區有人就通知", NIGHT),
    ("夜班的時候倉庫有人就通知", NIGHT),
    ("下班後辦公室不能有人", {"start": "18:00", "end": "07:00"}),     # 下班 is no shift word: the general words as before
    ("每日班表上的人A區沒戴安全帽要警告", None),                       # 班表 is a roster
    # round 2: words next to 夜班 that are no edge
    ("樓下夜班有人沒戴安全帽要警告", NIGHT),                          # 樓下 is downstairs, not 下夜班
    ("Alert if a worker from the night shift has no hard hat in Zone A", NIGHT),
    ("夜班時間A區不能有人", NIGHT),
    # round 3: 不要 alone is no exclusion, and 後半段 is a part of the shift
    ("夜班不要有人進入A區", NIGHT),
    # round 3: a shift as part of a person names who, not when: no window and no problem
    ("夜班班長說A區有人沒戴安全帽要警告", None),
    ("If the night shift supervisor sees anyone in Zone A without a hard hat, alert", None),
    ("A區有人沒戴安全帽要通知小夜班主管", None),
    # round 4: the shift as another thing
    ("早班車到了以後A區有人沒戴安全帽要警告", None),
    # round 5: a day kind before a shift, and 一下, are no second shift and no 下夜班
    ("平日夜班A區有人沒戴安全帽要警告", NIGHT),
    ("假日早班B區超過3個人就提醒我", DAY),
    ("注意一下夜班A區有人沒戴安全帽", NIGHT),
    # round 6: more kinds of day before a shift; "working days" is no shift
    ("本日早班B區超過3個人就提醒我", DAY),
    ("隔日早班B區超過3個人就提醒我", DAY),
    ("工作日夜班A區沒戴安全帽要警告", NIGHT),
    ("Alert me on working days if anyone in Zone A has no hard hat", None),
    # round 7: 這晚 / 整晚 / 次日 belong to the day, not a second shift
    ("這晚夜班A區有人沒戴安全帽要警告", NIGHT),
    ("整晚夜班A區有人沒戴安全帽要警告", NIGHT),
    ("次日早班B區超過3個人就提醒我", DAY),
    # round 8: 星期日 / 禮拜日 / 翌日 belong to the day too
    ("星期日夜班A區有人沒戴安全帽要警告", NIGHT),
    ("禮拜日夜班A區有人沒戴安全帽要警告", NIGHT),
    ("翌日早班B區超過3個人就提醒我", DAY),
    # round 11: 前 / 後 that belong to a place, a leaving-out word in another clause, 同仁 (the shift's people), and a
    # clock time inside the shift
    ("夜班時有人進入A區後沒戴安全帽超過5秒要警報", NIGHT),
    ("夜班每次有人進入A區前都要警告", NIGHT),
    ("夜班同仁進入A區沒戴安全帽要警告", NIGHT),
    ("On the night shift, alert me if anyone in Zone A has no hard hat, ignore forklifts", NIGHT),
    ("Alert if anyone in Zone A has no hard hat on the night shift, helmets are optional for visitors", NIGHT),
    # round 13: a time said plainly (晚上, 下午, pm) wins even outside the shift; only an hour that could be morning or
    # evening is a clash
    ("早班晚上10點以後A區不能有人", {"start": "22:00", "end": "06:00"}),
    ("夜班晚上9點到早上6點A區不能有人", {"start": "21:00", "end": "06:00"}),
    ("夜班晚上9點以後A區不能有人", {"start": "21:00", "end": "06:00"}),
    ("中班下午1點到晚上10點A區不能有人", {"start": "13:00", "end": "22:00"}),
    ("Alert if anyone enters Zone A on the night shift from 9 pm to 6 am", {"start": "21:00", "end": "06:00"}),
    # round 16: with a plain clock time, who gets the alert and a shift word the site lacks leave the time alone
    ("通知夜班，晚上11點以後A區有人就通知", {"start": "23:00", "end": "06:00"}),
    ("小夜班晚上10點以後A區不能有人", {"start": "22:00", "end": "06:00"}),
    # round 15: 還沒戴 is the hard-hat rule, not 「還沒開始」; 外出 is going out; 班次 is no 日班
    ("夜班有人還沒戴安全帽就進A區要警告", NIGHT),
    ("夜班外出的人沒戴安全帽要警告", NIGHT),
    ("每日班次結束前A區不能有人", None),
    # round 13: 其中 / 1日 / 剩下 / 注意下 belong to the words before; "aren't optional" leaves nothing out
    ("其中夜班A區有人就通知", NIGHT),
    ("12月1日早班B區超過3個人就提醒我", DAY),
    ("剩下夜班A區有人就通知", NIGHT),
    ("請注意下夜班A區有人沒戴安全帽", NIGHT),
    ("Hard hats aren't optional on the night shift, alert if anyone in Zone A has no hard hat", NIGHT),
    ("中班下午5點以後A區不能有人", {"start": "17:00", "end": "22:00"}),     # round 12: an open end ends with the shift
    ("早班10點以後A區不能有人", {"start": "10:00", "end": "14:00"}),
    ("Alert me if anyone enters Zone A on the day shift after 10 am", {"start": "10:00", "end": "14:00"}),
    ("夜班晚上11點以後A區不能有人", NIGHT | {"start": "23:00"}),
    # round 9: a configured shift name inside a person, a flight or a roster
    ("夜班長說A區不能有人", None),
    ("早班機起飛前A區不能有人", None),
    ("照中班表，A區不能有人", None),
    ("其中班長要注意A區有人沒戴安全帽", None),
    # round 4: 前往 / 後勤 are no edges; 今晚夜班 is one shift
    ("夜班前往A區的人沒戴安全帽要警告", NIGHT),
    ("夜班後勤人員在A區沒戴安全帽要警告", NIGHT),
])
def test_words_near_shift_names_that_are_fine(site, text, window):
    res = parse(text, *site, llm=None, shifts=_shifts())
    assert (res.rule.time_window.model_dump() if res.rule.time_window else None) == window
    assert not any("班別" in p or "時段" in p for p in res.problems), res.problems


@pytest.mark.parametrize("text, expected", CASES, ids=[c[0] for c in CASES])
def test_the_dev_sentences_parse_the_same_with_the_default_shifts(site, text, expected, monkeypatch):
    """The server always passes the shifts (round 3 of the review: nothing guarded that the dev sentences, which name
    no shift, come out exactly as before)."""
    from sayguard.detectors import open_vocab
    monkeypatch.setattr(open_vocab, "is_available", lambda: True)
    a, b = parse(text, *site, llm=None), parse(text, *site, llm=None, shifts=_shifts())
    assert (a.rule is None) == (b.rule is None) and a.problems == b.problems
    if a.rule is not None:
        assert a.rule.model_dump(exclude={"id", "created_at"}) == b.rule.model_dump(exclude={"id", "created_at"})


def test_the_same_shift_twice_is_one_window_and_other_problems_are_no_time_problems(site):
    res = parse("夜班A區有人就通知，夜班也要記錄", *site, llm=None, shifts=_shifts())
    assert res.rule.time_window.model_dump() == NIGHT and res.time_problems == []
    res = parse("夜班C區有人就通知", *site, llm=None, shifts=_shifts())         # C區: no such zone
    assert res.problems and res.time_problems == []


def test_a_site_shift_named_like_a_pair_is_one_shift(site):
    both = [{"id": "dn", "name": {"zh": "日夜班"}, "start": "06:00", "end": "06:00"}]
    both[0]["end"] = "05:59"
    res = parse("日夜班A區沒戴安全帽要警告", *site, llm=None, shifts=both)
    assert res.rule.time_window.model_dump() == {"start": "06:00", "end": "05:59"} and res.time_problems == []


def test_names_a_time():
    assert parser.names_a_time("夜間停車場") and parser.names_a_time("After Hours Store")
    assert parser.names_a_time("Overnight Store") and parser.names_a_time("下班後休息室")
    assert not parser.names_a_time("卸貨區") and not parser.names_a_time("Loading Bay")


def test_names_overlap_as_the_parser_matches_names():
    assert parser.names_overlap("夜班區", "夜班") and parser.names_overlap("夜班", "夜班區")
    assert parser.names_overlap("大门", "大門") and parser.names_overlap("Ga te", "Gate")
    assert not parser.names_overlap("卸貨區", "夜班") and not parser.names_overlap("Yard", "Night shift")


def test_a_configured_long_shift_name_is_used_and_the_short_one_inside_it_is_not():
    # a hand-written local.yaml may hold 夜班 and 小夜班 together (PUT /api/shifts would refuse the second as new)
    cfg = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    late = _shifts() + [{"id": "late", "name": {"zh": "小夜班"}, "start": "16:00", "end": "00:00"}]
    res = parse("小夜班A區有人就通知", cfg["cameras"], cfg["zones"], llm=None, shifts=late)
    assert res.rule.time_window.model_dump() == {"start": "16:00", "end": "00:00"} and res.problems == []


def test_zone_names_are_no_shift_names(site):
    """A zone called 夜班區 is a place, and a shift called 入口 does not make 「入口有人」 a timed rule: zone and camera
    names are blanked out before shift names are looked for."""
    cams, zones = site
    zones2 = dict(zones, nz={"zh": "夜班區", "en": "Night Bay"})
    cams2 = cams + [{"id": "cam11", "name": "Bay", "zone": "nz"}]
    res = parse("夜班區有人就通知", cams2, zones2, llm=None, shifts=_shifts())
    assert res.rule.zones == ["nz"] and res.rule.time_window is None and res.problems == []
    odd = _shifts() + [{"id": "gate", "name": {"zh": "入口"}, "start": "08:00", "end": "17:00"}]
    res = parse("入口有人就通知", cams, zones, llm=None, shifts=odd)
    assert res.rule.zones == ["entrance"] and res.rule.time_window is None


def test_the_shift_overrides_a_window_the_llm_made_up(site):
    llm = FakeLLM({"name": "夜班安全帽", "type": "no_helmet", "cameras": ["*"], "zones": ["zone_a"],
                   "time_window": {"start": "20:00", "end": "08:00"}, "min_duration_s": 5, "severity": "high",
                   "message": "未戴安全帽"})
    res = parse("夜班進A區沒戴安全帽超過5秒要警報", *site, llm=llm, shifts=_shifts())
    assert res.parser == "llm+check" and res.rule.time_window.model_dump() == NIGHT
    assert any(n.startswith("time_window:") for n in res.notes), res.notes


# ---- camera names inside other camera names, and LLM titles that mangle them --------------
@pytest.fixture(scope="module")
def warehouse() -> tuple[list[dict], dict[str, dict]]:
    cfg = yaml.safe_load((DEFAULT_CONFIG.parent / "warehouse.yaml").read_text(encoding="utf-8"))
    return [dict(c, zones=list(cfg["zones"])) for c in cfg["cameras"]], cfg["zones"]


def test_longest_camera_name_wins(warehouse):
    # cam04 is "North Aisle", cam05 "North Aisle East": the sentence names cam05 only
    res = parse("North Aisle East出現人形機器人就提醒我", *warehouse, llm=None)
    assert res.rule.cameras == ["cam05"] and res.rule.name == "North Aisle East 偵測到人形機器人"
    assert parse("North Aisle出現人形機器人就提醒我", *warehouse, llm=None).rule.cameras == ["cam04"]


def test_llm_title_that_mangles_a_name_is_replaced(warehouse):
    llm = FakeLLM({"name": "北 aisle東出現人形機器人", "type": "object_present", "cameras": ["cam04", "cam05"],
                   "zones": [], "object": "humanoid_robot", "severity": "medium", "message": "x"})
    res = parse("North Aisle East出現人形機器人就提醒我", *warehouse, llm=llm)
    assert res.rule.cameras == ["cam05"] and res.rule.name == "North Aisle East 偵測到人形機器人"

# ---- numbered places and cameras this site does not have; impossible times ----------------
@pytest.mark.parametrize("text, missing", [
    ("三號走道有人就通知我", "3號走道"),          # was read as camera 3 (North Aisle West)
    ("九號走道有人停留超過5秒就通知我", "9號走道"),
    ("Tell me if an AMR enters aisle 3", "aisle 3"),   # was the whole site, no problem
    ("Warn me if a forklift is at door two", "door two"),
])
def test_unknown_numbered_place_is_a_problem_not_a_camera(warehouse, text, missing):
    res = parse(text, *warehouse, llm=None)
    assert res.rule.cameras == ["*"] and any(missing in p for p in res.problems)


@pytest.mark.parametrize("text", ["七號走道有人就通知我", "7號走道有人停留超過八秒就跟我說",
                                  "Alert me if anyone enters aisle seven.", "Tell me whenever an AMR shows up on the loading dock."])
def test_configured_places_are_not_flagged(warehouse, text):
    assert parser.unknown_zones(text, *warehouse) == [] and parser.unknown_cameras(text, *warehouse) == []


@pytest.mark.parametrize("text, number", [("11號攝影機沒戴安全帽要警告", "11"), ("camera 15: warn about missing hard hats", "15")])
def test_camera_the_site_does_not_have_is_a_problem(site, text, number):
    res = parse(text, *site, llm=None)
    assert any(number in p for p in res.problems)


def test_camera_numbers_still_name_cameras(site):
    assert parse("5號攝影機有人沒戴安全帽超過十秒就警告", *site, llm=None).rule.cameras == ["cam05"]
    assert parse("3號有人沒戴安全帽", *site, llm=None).rule.cameras == ["cam03"]   # a bare N號 is still a camera
    assert parse("第3支攝影機有人沒戴安全帽", *site, llm=None).rule.cameras == ["cam03"]


@pytest.mark.parametrize("text", ["25點到26點倉庫不能有人", "99點以後倉庫不能有人",
                                  "after 30 alert me if anyone is in the warehouse", "10:75到11點入口不能有人"])
def test_impossible_time_is_a_problem_not_wrapped(site, text):
    res = parse(text, *site, llm=None)
    assert res.rule.time_window is None and any("時間" in p or "time" in p for p in res.problems)


def test_midnight_as_24_still_parses(site):
    assert parse("晚上10點到24點倉庫不能有人", *site, llm=None).rule.time_window.model_dump() == \
        {"start": "22:00", "end": "00:00"}


@pytest.mark.parametrize("bad", ["three", "3.5x", [3], float("nan"), -2])
def test_llm_threshold_that_is_no_number_does_not_crash(site, bad):
    llm = FakeLLM({"name": "人太多", "type": "person_count_over", "cameras": ["*"], "zones": [],
                   "threshold": bad, "severity": "medium", "message": "x"})
    res = parse("人太多要提醒我", *site, llm=llm)       # used to raise ValueError -> HTTP 500
    assert res.rule is None or res.rule.threshold is None or res.rule.threshold >= 0


def test_negative_llm_duration_is_dropped(site):
    llm = FakeLLM({"name": "倉庫有人", "type": "person_present", "cameras": ["*"], "zones": ["warehouse"],
                   "min_duration_s": -5, "severity": "medium", "message": "x"})
    assert parse("倉庫有人就通知我", *site, llm=llm).rule.min_duration_s >= 0


# ---- unsupported open-vocabulary objects when torch is missing (A14 / Issue #30) ----
def test_spoken_rule_unsupported_object_without_torch(site, monkeypatch):
    from sayguard.detectors import open_vocab
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)

    # Without torch/ultralytics open_vocab runtime, new object rules return clear unsupported problem
    res = parse("梯子靠近人要警報", *site, llm=None)
    assert res.rule is not None
    assert "這台設備還不支援這種物件" in res.problems

    res2 = parse("倉庫裡有人靠近梯子3公尺內要立刻警告", *site, llm=None)
    assert res2.rule is not None
    assert "這台設備還不支援這種物件" in res2.problems

    # English phrasing
    res_en = parse("Warn immediately if a person is within 2 meters of a ladder in the warehouse", *site, llm=None)
    assert res_en.rule is not None
    assert "this device does not support this object yet" in res_en.problems

    # Rules without spoken new objects (e.g. hard hat, person count) are unaffected
    res_hh = parse("A區沒戴安全帽超過5秒就警告", *site, llm=None)
    assert res_hh.rule is not None
    assert res_hh.problems == []


def test_supported_objects_allow_known_classes_and_reject_unknown(site, monkeypatch):
    from sayguard.detectors import open_vocab
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)

    # If a detector explicitly supports forklift (e.g. site detector), forklift is accepted
    res_known = parse("堆高機靠近人要警報", *site, llm=None, supported_objects={"forklift", "person"})
    assert res_known.rule is not None
    assert "這台設備還不支援這種物件" not in res_known.problems

    # But another object (ladder) not in supported_objects is rejected
    res_unknown = parse("如果3號攝影機看到梯子就通知我", *site, llm=None, supported_objects={"forklift", "person"})
    assert res_unknown.rule is not None
    assert "這台設備還不支援這種物件" in res_unknown.problems


def test_without_open_vocabulary_the_site_detectors_own_objects_still_parse(site, monkeypatch):
    """Called with no detector named (as the eval scripts do), a machine without PyTorch must still accept forklifts."""
    from sayguard.detectors import open_vocab
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)
    assert parse("堆高機靠近人要警報", *site, llm=None).problems == []
    assert parse("Warn me if a person is near a forklift", *site, llm=None).problems == []


@pytest.mark.parametrize("obj, supported, ok", [
    ("robot", {"mobile_robot"}, True),            # a group word is served by any member
    ("robot", {"person"}, False),
    ("Forklifts", {"forklift"}, True),            # case and plural
    ("pallet jack", {"pallet_truck"}, True),      # synonym
    ("ladder", {"forklift", "person"}, False),
])
def test_object_problems_match_names_the_way_the_detector_does(obj, supported, ok):
    from sayguard.rules.model import Rule
    from sayguard.rules.parser import object_problems
    rule = Rule(name="x", type="object_present", cameras=["*"], zones=[], object=obj, message="x")
    assert (object_problems(rule, "x", supported_objects=supported) == []) is ok


def test_the_english_refusal_names_the_object_when_the_detector_is_named(site, monkeypatch):
    from sayguard.detectors import open_vocab
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)
    res = parse("Warn me if a person is near a ladder", *site, llm=None, supported_objects={"forklift", "person"})
    assert res.problems == ["this device does not support this object yet"]


def test_the_fallback_to_the_extractor_keeps_the_object_check_settings(site, monkeypatch):
    """When the LLM's rule is not valid the sentence is parsed again by the extractor; that second parse must be given
    the same supported_objects."""
    from sayguard.detectors import open_vocab
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)
    bad = {"name": "梯子", "type": "object_present", "object": "ladder", "cameras": ["*"], "zones": [],
           "severity": "critical", "message": "x"}                               # not low|medium|high
    res = parse("梯子靠近人要警報", *site, llm=FakeLLM(bad), supported_objects={"ladder", "person"})
    assert any("not a valid rule" in n for n in res.notes) and res.rule is not None
    assert res.problems == []                                                    # the ladder is named as supported
    res = parse("梯子靠近人要警報", *site, llm=FakeLLM(bad))
    assert any("not a valid rule" in n for n in res.notes) and res.problems == ["這台設備還不支援這種物件"]
