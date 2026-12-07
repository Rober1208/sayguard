"""Natural language (Mandarin or English) -> Rule.

Qwen2.5-1.5B drafts rule JSON through Ollama on the PC or through HailoRT GenAI
in the SayGuard process on the UGen300. A deterministic extractor checks it.
Anything the sentence states explicitly (numbers, distances, times, the object word, the rule type keywords)
overrides the LLM when the two disagree, and the result is shown to the user for
confirmation before it is activated.  Without an LLM the extractor alone is used.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from .model import RULE_TYPES, Rule

# zh/simplified/en object words -> English class name for YOLO-World
OBJECTS: list[tuple[str, str, str]] = [
    # (regex, english class, zh display); first match wins, so longer names come first
    # site-detector classes (site mode); before "pallet" and "truck"
    # 棧板車 is what Taiwan calls it most; without it "棧板" below makes it a pallet, which the site detector does not find
    (r"棧板車|栈板车|托板車|托板车|拖板車|拖板车|油壓車|油压车|pallet ?(truck|jack)s?", "pallet_truck", "托板車"),
    (r"人形機器人|人形机器人|humanoid( ?robot)?s?", "humanoid_robot", "人形機器人"),
    (r"移動機器人|移动机器人|自主移動機器人|搬運機器人|搬运机器人|自走車|自走车|(?<![a-z])amrs?(?![a-z])|mobile ?robots?",
     "mobile_robot", "移動機器人"),
    (r"搬運車|搬运车|無人搬運車|无人搬运车|(?<![a-z])agvs?(?![a-z])|transporters?", "transporter", "搬運車"),
    # any robot at all: the engine matches every robot class (model.CLASS_GROUPS)
    (r"機器人|机器人|(?<![a-z])robots?(?![a-z])", "robot", "機器人"),
    (r"堆高機|堆高机|叉車|叉车|forklift", "forklift", "堆高機"),
    (r"手推車|手推车|推車|推车|hand ?cart|trolley", "hand cart", "推車"),
    (r"梯子|爬梯|ladder", "ladder", "梯子"),
    (r"滅火器|灭火器|fire extinguisher", "fire extinguisher", "滅火器"),
    (r"明火|火焰|火災|火灾|(?<![滅灭])火(?!車)|fire|flame", "fire", "火焰"),
    (r"煙霧|烟雾|濃煙|浓烟|smoke", "smoke", "煙霧"),
    (r"紙箱|纸箱|箱子|cardboard box|box", "cardboard box", "箱子"),
    (r"棧板|栈板|托盤|托盘|pallet", "pallet", "棧板"),
    (r"挖土機|挖土机|挖掘機|挖掘机|怪手|excavator", "excavator", "挖土機"),
    (r"吊車|吊车|起重機|起重机|crane", "crane", "吊車"),
    (r"卡車|卡车|貨車|货车|truck", "truck", "卡車"),
    (r"機車|机车|摩托車|摩托车|motorcycle|scooter", "motorcycle", "機車"),
    (r"腳踏車|脚踏车|自行車|自行车|bicycle|bike", "bicycle", "腳踏車"),
    (r"汽車|汽车|轎車|轿车|(?<!\w)car(?!\w)", "car", "汽車"),
    (r"反光背心|安全背心|safety vest|vest", "safety vest", "反光背心"),
    (r"手機|手机|cell ?phone|mobile phone|phone", "cell phone", "手機"),
    (r"背包|backpack", "backpack", "背包"),
    (r"香菸|香烟|菸|烟蒂|cigarette", "cigarette", "香菸"),
    (r"刀子|刀具|knife", "knife", "刀子"),
    (r"水桶|bucket", "bucket", "水桶"),
    (r"電鑽|电钻|drill", "power drill", "電鑽"),
    (r"狗|dog", "dog", "狗"),
]
ZH_OBJ = {en: zh for _, en, zh in OBJECTS}

CN_NUM = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "两": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "半": 0.5}

HELMET = r"安全帽|工程帽|工地帽|頭盔|头盔|帽子|hard ?hats?|helmets?"
PERSON_COUNT = r"(?:超過|超过|多於|多于|大於|大于|more than|over|exceeds?)\s*(\d+(?:\.\d+)?)\s*(?:個人|个人|位|名|人|people|persons?|workers?)"
# "N or more" / "at least N" / N人以上 -> more than N-1
PERSON_ATLEAST = (r"(?:(\d+)\s*(?:or more|and more|\+)\s*(?:people|persons?|workers?)|at least\s*(\d+)\s*(?:people|persons?|workers?)|"
                  r"(\d+)\s*(?:個人|个人|位|名|人)\s*(?:以上|或以上))")
DISTANCE = r"(\d+(?:\.\d+)?)\s*(?:公尺|米|m\b|meters?|metres?)"
NEAR = (r"內|内|以內|以内|之內|之内|範圍|范围|靠近|接近|附近|距離|距离|保持|不到|小於|小于|少於|少于|"
        r"within|near|close to|closer than|less than|away from|distance")
PRESENT_PERSON = r"有人|人員|人员|任何人|閒雜人等|闲杂人等|anyone|someone|any ?body|people|persons?|workers?"
ENTER = (r"進入|进入|闖入|闯入|出現|出现|逗留|停留|待|留在|不能有人|不准有人|禁止進入|禁止进入|禁止|不得進入|"
         r"有人(?=就|便|時|时|的話|的话)|enter|inside|present|in the|on the|at the|stays?|remains?|linger|loiter")
# prohibitions that imply people even when the sentence names nobody ("22點到6點倉庫禁止進入")
NO_ENTRY = r"禁止進入|禁止进入|不得進入|不得进入|不准進入|不准进入|禁止闖入|禁止闯入|no entry|keep out"
APPEAR = r"出現|出现|看到|偵測到|侦测到|發現|发现|有|appears?|detected|seen|visible|present"
HIGH = r"立刻|立即|馬上|马上|緊急|紧急|危險|危险|嚴重|严重|immediately|urgent|danger"
LOW = r"記錄|记录|留意|注意一下|log only|just log"


CN_INT = r"[零〇一二兩两三四五六七八九十]{1,3}"
# a length unit follows; used to tell 1點5公尺 (1.5 m) from 10點5分 (a time)
LENGTH_AHEAD = r"(?=\s*(?:公尺|米|m\b|meters?|metres?))"
EN_NUM = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
# English number words are converted only before a count/length/time unit, like the Chinese ones,
# so "no one" or "one of the trucks" are left alone
EN_UNIT_AHEAD = (r"(?=[\s-]*(?:people|persons?|workers?|metres?|meters?|m\b|seconds?|secs?\b|"
                 r"minutes?|mins?\b))")


def _cn_int(s: str) -> int | None:
    """一..九十九 -> int; None for 兩三 ("two or three"), which has no single value."""
    try:
        if s == "十":
            return 10
        if s.startswith("十"):
            return 10 + CN_NUM[s[1]]
        if s.endswith("十"):
            return CN_NUM[s[0]] * 10
        if "十" in s:
            return CN_NUM[s[0]] * 10 + CN_NUM[s[2]]
        return CN_NUM[s]
    except (KeyError, IndexError):
        return None


def _norm(text: str) -> str:
    # NFKC: full-width letters and digits from a Taiwanese IME (Ｂ區, ３公尺) read as ASCII
    t = unicodedata.normalize("NFKC", text).strip()
    t = re.sub(r"(?<=[A-Za-z0-9])\s+(?=[區区])", "", t)          # "A 區" is the zone A區
    t = t.translate(str.maketrans("０１２３４５６７８９：．", "0123456789:."))

    # decimals before a length unit: 一點五公尺 / 1點5米 / 一點二五公尺 -> 1.5 / 1.5 / 1.25.
    # Without this 點 is read as a classifier and DISTANCE picks the 5 of 1點5.
    def dec(m: re.Match) -> str:
        whole = int(m[1]) if m[1].isascii() else _cn_int(m[1])
        frac = m[2] if m[2].isascii() else "".join(str(CN_NUM[c]) for c in m[2])
        return m[0] if whole is None else f"{whole}.{frac}"
    t = re.sub(rf"([0-9]+|{CN_INT})[點点]([0-9]+|[零〇一二三四五六七八九]+){LENGTH_AHEAD}", dec, t, flags=re.I)

    # Chinese numerals directly before a unit/classifier -> digits (covers 一..九十九)
    def cn(m: re.Match) -> str:
        v = _cn_int(m.group(1))
        return m.group(0) if v is None else str(v) + m.group(2)
    t = re.sub(rf"({CN_INT})(個|个|位|名|人|公尺|米|點|点|秒|分|號|号|支|台)", cn, t)

    # "and a half" after a length: 兩公尺半 / 2米半 -> 2.5公尺 / 2.5米; a bare 半公尺 is 0.5 m.
    # A unit is required before 半, so times such as 10點半 are untouched.
    t = re.sub(r"(\d+(?:\.\d+)?)\s*(公尺|米)半", lambda m: f"{float(m[1]) + 0.5}{m[2]}", t)
    t = re.sub(r"(?<![0-9.])半(?=\s*(?:公尺|米))", "0.5", t)

    t = re.sub(rf"\b({'|'.join(EN_NUM)})\b{EN_UNIT_AHEAD}", lambda m: str(EN_NUM[m[1].lower()]), t, flags=re.I)
    return t


def _has(pat: str, text: str) -> bool:
    return re.search(pat, text, re.I) is not None


def _is_zh(text: str) -> bool:
    return re.search(r"[一-鿿]", text) is not None


@dataclass
class Evidence:
    """What the sentence says explicitly; used to check (and override) the LLM."""
    type: str | None = None
    object: str | None = None
    threshold: float | None = None
    time_window: dict | None = None
    min_duration_s: float | None = None
    severity: str | None = None
    cameras: list[str] = field(default_factory=list)
    zones: list[str] = field(default_factory=list)
    time_error: str | None = None     # a time the sentence gives that is no time of day ("25點")
    shift_error: tuple[str, str] | None = None   # (kind, words): a shift it cannot use (B12, _shift_window)


@lru_cache(maxsize=1)
def _t2s():
    try:
        from opencc import OpenCC
        return OpenCC("t2s")
    except Exception:  # optional: without it only 區/区 is folded
        return None


@lru_cache(maxsize=1)
def _s2tw():
    try:
        from opencc import OpenCC
        return OpenCC("s2twp")
    except Exception:
        return None


def _to_traditional(s: str) -> str:
    """The 1.5B LLM sometimes answers in simplified characters; the UI is Taiwanese Mandarin."""
    cc = _s2tw()
    return cc.convert(s) if cc else s


@lru_cache(maxsize=512)
def _fold(s: str) -> str:
    """Traditional -> simplified, so "仓库" in a typed rule matches the configured zone "倉庫"."""
    cc = _t2s()
    return cc.convert(s) if cc else s


EN_WORD = {i: w for w, i in EN_NUM.items()}
CN_DIGIT = "零一二三四五六七八九十"


def _name_pattern(name: str) -> str:
    """Regex for a zone or camera display name as people say it: the name normalised like the
    sentence (七號走道 -> 7號走道), a number as digits, a Chinese numeral or an English word
    ("aisle seven"), and a trailing 區 optional when at least two characters remain (碼頭區 -> 碼頭)."""
    n = _fold(_norm(name))
    optional_qu = len(n) >= 3 and n[-1] in "區区"
    if optional_qu:
        n = n[:-1]
    out, i = "", 0
    for m in re.finditer(r"\d+", n):
        out += re.escape(n[i:m.start()])
        v = int(m.group())
        alts = [m.group()] + ([CN_DIGIT[v]] if v <= 10 else []) + ([EN_WORD[v]] if v in EN_WORD else [])
        out += "(?:" + "|".join(alts) + ")"
        i = m.end()
    out += re.escape(n[i:])
    out = out.replace(r"\ ", r"[\s-]*").replace("區", "[區区]")
    return out + ("(?:[區区])?" if optional_qu else "")


def name_in(name: str, text: str) -> bool:
    """Would the parser find `name` in `text` (as it finds a zone or shift name in a sentence)?"""
    name, text = str(name or "").strip(), str(text or "").strip()
    return bool(name and text) and re.search(_name_pattern(name), _fold(_norm(text)), re.I) is not None


def names_overlap(a: str, b: str) -> bool:
    """Would the parser find one of two names inside the other (B12: a zone name and a shift name must not)?  Matched
    as names are in a sentence: traditional and simplified, full width, spaces, a trailing 區 left out."""
    a, b = str(a or "").strip(), str(b or "").strip()
    if not a or not b:
        return False
    return (re.search(_name_pattern(a), _fold(_norm(b)), re.I) is not None
            or re.search(_name_pattern(b), _fold(_norm(a)), re.I) is not None)


def names_a_time(text: str) -> bool:
    """Does the parser read a time out of this text on its own (夜間, 下班後, "after hours", 10點以後)?  B12: such a word
    in a zone name would give every rule about that zone a time window."""
    return _time_window(_norm(str(text or ""))) is not None


# "3號走道" / "3號門" name a place, not camera 3: a bare N號 is a camera only when no place noun follows
PLACE_NOUN_ZH = r"走道|通道|走廊|閘門|闸门|大門|大门|門|门|出口|入口|碼頭|码头|月台|貨架|货架|倉庫|仓库|區|区|道|線|线|棟|栋|樓|楼"
CAMERA_NUMBER = re.compile(
    r"(?:cam(?:era)?\s*0?(\d{1,2}))|"
    rf"(?:(\d{{1,2}})\s*[號号]\s*(?:攝影機|摄影机|鏡頭|镜头|相機|相机)?(?!\s*(?:{PLACE_NOUN_ZH})))|"
    r"(?:第\s*(\d{1,2})\s*(?:支|台|個|个)?\s*(?:攝影機|摄影机|鏡頭|镜头))", re.I)


def _camera_numbers(ftext: str) -> list[str]:
    """Camera ids a (zone-blanked, folded) sentence names by number, configured or not."""
    return [f"cam{int(next(g for g in m.groups() if g)):02d}" for m in CAMERA_NUMBER.finditer(ftext)]


def _match_scope(text: str, cameras: list[dict], zones: dict[str, dict]) -> tuple[list[str], list[str]]:
    zs: list[str] = []
    ftext = _fold(text)
    for zid, names in zones.items():
        cands = {zid, names.get("en", ""), names.get("zh", "")}
        for c in cands:
            if not c:
                continue
            if re.search(_name_pattern(c), ftext, re.I):
                zs.append(zid)
                break
    # camera numbers are read with the zone names blanked out: 7號走道 names aisle 7, not camera 7
    for zid in zs:
        for c in (zones[zid].get("en", ""), zones[zid].get("zh", "")):
            if c:
                ftext = re.sub(_name_pattern(c), " ", ftext, flags=re.I)
    cams: list[str] = []
    ids = {c["id"] for c in cameras}
    for cid in _camera_numbers(ftext):
        if cid in ids:
            cams.append(cid)
    # camera display names ("Loading Dock"), longest first and each one blanked out once found, so
    # "North Aisle East" names that camera only, not also the "North Aisle" camera inside it
    rest, named = text, set()
    for c in sorted(cameras, key=lambda c: len(c.get("name") or ""), reverse=True):
        pat = re.escape(c.get("name") or "")
        if c.get("name") and re.search(pat, rest, re.I):
            named.add(c["id"])
            rest = re.sub(pat, " ", rest, flags=re.I)
    cams += [c["id"] for c in cameras if c["id"] in named and c["id"] not in cams]
    return cams, zs


PM = r"晚上|夜|下午|傍晚|pm|p\.m\."
# am/pm as typed or transcribed: pm, p.m., p.m, p m (but not the start of "amp" or "pmt")
AMPM = r"[ap]\.?\s?m\.?(?![a-z])"


def _ampm(s: str | None) -> str:
    """'p.m.' / 'P M' -> 'pm', so to24 sees one spelling."""
    return re.sub(r"[.\s]", "", s or "").lower()


# Words that name a shift, configured or not (小夜班, 大夜班, 白班, "graveyard shift"): one the site does not have is
# reported, never taken for the nearest configured one.  Not 上班 / 下班 / 加班 / 值班, nor 班表 / 班長 / 班機.
SHIFT_WORD_ZH = re.compile(r"(?:(?:週|周|星期)[一二三四五六日天]|[大小深半早中晚夜白日午]{1,2}|[早中晚夜白日][天間间]|[上下]午"
                           r"|[甲乙丙丁]|第[一二三四五六1-6])班(?![表长長级級机機次])"
                           r"|[大小]夜(?![間间裡里晚班燈灯])")
SHIFT_WORD_EN = re.compile(r"(?<![A-Za-z0-9])(?:(?:late|early)[\s-]+night|overnight|day|night|evening|morning|afternoon|"
                           r"graveyard|swing|late|early|first|second|third|1st|2nd|3rd|[4-9]th|am|pm)[\s-]+shifts?(?![A-Za-z])"
                           r"|(?<![A-Za-z])(?:on|working)\s+(?:nights|lates|earlies)(?![A-Za-z])", re.I)
# "day and evening shifts": two shifts, the first without its own "shift"
SHIFT_PAIR_EN = re.compile(r"(?<![A-Za-z])(?:day|night|evening|morning|afternoon|graveyard|swing|late|early)\s*"
                           r"(?:,|and|or|&|/)\s*(?:the\s+)?(?:day|night|evening|morning|afternoon|graveyard|swing|late|early)"
                           r"[\s-]+shifts?(?![A-Za-z])", re.I)
# 日夜班 / 早中班 / 早、中班 / 中夜班: two shifts in one word (compared in the code: the two characters must differ).  Not
# 大夜班 / 小夜班, and not 今晚夜班 / 平日夜班 / 假日早班 / 本日早班 / 工作日夜班 (晚 and 日 there belong to the day)
SHIFT_PAIR_ZH = re.compile(r"(?<![今昨明傍每当當平假週周節节本隔作這这整次期拜翌其0-9])([早中晚夜日白])\s*[、,，/和与與及跟或]?\s*([早中晚夜日白])班")
# A shift name used as an edge ("夜班結束後", "早班下班後", "下夜班", "after the night shift", "once the day shift is over")
# is no time window of its own: reported, never turned into the shift's window, which would be the opposite of what was
# said.  後門 / 前面 / 後勤 / 前往 are not edges (後段 / 後半段, a part of the shift, is reported below: round 14).
SHIFT_EDGE_ZH_AFTER = re.compile(r"\s*(?:(?:一\s*)?(?:結束|结束|開始|开始|下班|收工|完了|做完|走了|交班|换班|換班)"
                                 r"(?:了)?(?:以後|以后|之後|之后|以前|之前|[後后]|前)?"
                                 r"|以後|以后|之後|之后|以前|之前|[後后](?![門门面方院段半勤])|前(?![門门面方院台段半往]))")
# A shift name as a person or a group ("夜班主管", "the night shift supervisor", "夜班班長說") or as another thing (早班車,
# the early bus): who or what, not when.  Such a mention gives no window and no problem.  After a verb of telling
# ("通知夜班", "tell the night shift") it is who gets the alert, which a rule cannot choose yet: a time problem.
SHIFT_ROLE_ZH_AFTER = re.compile(r"\s*(?:主管|班長|班长|組長|组长|領班|领班|經理|经理|負責人|负责人|主任|幹部|干部|車|车)")
SHIFT_ROLE_EN_AFTER = re.compile(r"\s+(?:supervisors?|managers?|leads?|leaders?|foremen|foreman|bosses|boss|chiefs?|bus|buses)\b",
                                 re.I)
SHIFT_ROLE_ZH_BEFORE = re.compile(r"(?:通知|告訴|告诉|提醒|傳給|传给|發給|发给|轉給|转给|交給|交给|打給|打给|叫|找)\s*$")
SHIFT_ROLE_EN_BEFORE = re.compile(r"(?:alert|tell|notify|warn|inform|call|message|page|remind|text|email)\s+(?:the\s+)?$",
                                  re.I)
# 下夜班 is coming off the night shift, but 樓下 / 以下 / 底下 / 地下 / 一下 end in 下 too
SHIFT_EDGE_ZH_OFF = re.compile(r"(?<![樓楼以底地其如在零一剩意留寫写記记放按看])下\s*$")
SHIFT_EDGE_EN_BEFORE = re.compile(r"(?:after|before|until|till|prior\s+to|ahead\s+of|following|post|late\s+in|"
                                  r"(?:the\s+)?(?:start|end|beginning|close)\s+of|"
                                  r"(?:the\s+)?(?:first|last|final|second)\s+(?:\w+\s+)?(?:hours?|minutes?|half)\s+of)"
                                  r"\s+(?:the\s+|a\s+)?$", re.I)
SHIFT_EDGE_EN_AFTER = re.compile(r"(?:'s\s+(?:first|last|final|second)\b|\s+(?:ends?|ended|ending|starts?|started|starting|begins?|beginning|change|changeover|"
                                 r"handover|finish(?:es|ed)?|(?:is|are|has|have)\s+(?:over|done|finished|ended|gone)|"
                                 r"goes\s+home|go\s+home|leaves?|left|clocks?\s+(?:out|off)|clocked\s+(?:out|off)|"
                                 r"(?:is|are)\s+(?:off|not\s+working)|(?:is|are)n'?t\s+working|"
                                 r"(?:has|have)n'?t\s+(?:started|begun)|(?:has|have)\s+not\s+(?:started|begun))\b)", re.I)
# A shift left out ("除了夜班以外", "非夜班", "沒有夜班的時候", "except on the night shift", "when there is no night shift"):
# the opposite window, so reported too
SHIFT_NOT_ZH_BEFORE = re.compile(r"(?:除了|(?<![清排去刪删解免])除|非|不是|不在|不含|不包括|排除|沒有|没有|沒|没)\s*(?:在\s*)?$")
# not 不要 alone: 「夜班不要有人進入A區」 is a night-shift rule; 「夜班不要管」, 「夜班時段以外」 and a closing 「夜班不用」 /
# 「夜班就不用了」 leave the shift out (「夜班不用戴…」 does not)
SHIFT_NOT_ZH_AFTER = re.compile(r"\s*(?:(?:時段|时段|時間|时间|的?時候|的?时候)?\s*(?:以外|之外|除外)|不用管|不用理|不用看|不要管"
                                r"|(?:就\s*)?(?:不用|不需要|不必)(?=\s*(?:$|[了管理看，,。.!！]))|不算|不包括|不含)")
SHIFT_NOT_EN_BEFORE = re.compile(r"(?:except|excluding|but\s+not|not|no|never|\w+n't|outside(?:\s+of)?|other\s+than|"
                                 r"apart\s+from"
                                 r"|unless(?:\s+(?:it'?s|it\s+is|during|on|in))?)\s+"
                                 r"(?:on\s+|during\s+|in\s+|for\s+)?(?:the\s+|a\s+)?$", re.I)
# The lists above are never complete (review round 10: 「夜班例外」, 「早班上班前」, "the night shift is exempt").  So also any
# word of leaving out or of an edge in the few characters after a Chinese shift name (up to the next comma), or a word of
# leaving out anywhere in an English sentence that names a shift, makes it a time problem: the owner picks the time on the
# card, and the rule never gets the shift's own window when the words may say the opposite.
SHIFT_CUE_SPAN = 8
SHIFT_SCAN = 80                  # how far before and after a shift name the patterns look
SHIFT_CUE_NOT_ZH = re.compile(r"例外|豁免|(?<![避以])免|不必|不需|不用|可以不|可不[用必戴]|算了|不算|除外|以外|之外"
                              r"|[時时][間间段]外|不適用|不适用")
SHIFT_CUE_EDGE_ZH = re.compile(r"開始|开始|開工|开工|結束|结束|完畢|完毕|過了|过了|[還还][沒没](?:開始|开始|到|上班|開工|开工)"
                               r"|未開|未开|下班|收工|收班|散班|交班|換班|换班|交接|做完|走了|以前|之前"
                               # an end time (round 14: 「夜班到凌晨2點」, 「夜班凌晨2點以前」 are not the whole shift)
                               r"|到\s*(?:凌晨|早上|上午|中午|下午|晚上|半夜)?\s*[\d一二兩两三四五六七八九十]+\s*[點点時时:：]")
# 前 / 後 only close to the name and before any place (round 11: 「夜班時有人進入A區後…」 is after entering, not after the
# shift; 「早班上班前」, 「早班過後」, 「夜班最後一小時」 are about the shift).  A part of the shift (「夜班後半段」, 「夜班前半段」,
# 「夜班後段」, 「夜班頭兩小時」) is no whole shift either (round 14)
SHIFT_CUE_SPAN_NEAR = 4
SHIFT_CUE_EDGE_ZH_NEAR = re.compile(r"(?<![門门然])[前後后](?![門门面方院勤往台])|[頭头]\s*[一二兩两三四五六七八九十\d]"
                                    r"|[上下中末]\s*[半段]|尾[聲声]")
SHIFT_CUE_NOT_ZH_NEAR = re.compile(r"^外(?![面套送賣卖勤出])")
# English: an end time in the shift's clause ("on the night shift until 2 am", "before 2 am on the night shift")
SHIFT_CUE_EDGE_EN = re.compile(r"(?<![A-Za-z])(?:until|till|before|up\s+to)\s+(?:\d|noon|midnight)", re.I)
# English: a word of leaving out in the shift's own clause, before it ("not required in Zone A on the night shift",
# "skip the night shift"), or right after it ("the night shift is exempt"); not in another clause (round 11: "…, ignore
# forklifts" leaves out no shift)
SHIFT_CUE_NOT_EN = re.compile(r"(?<![A-Za-z])(?:exempt(?:ed)?|skip(?:s|ped|ping)?|ignor(?:e|es|ed|ing)|"
                              r"(?<!not\s)(?<!n't\s)optional|"
                              r"not\s+(?:required|needed|necessary)|(?:is|are)n'?t\s+(?:required|needed|necessary)|"
                              r"(?:no|don'?t|doesn'?t|do\s+not|does\s+not)\s+need)(?![A-Za-z])", re.I)
SHIFT_CUE_NOT_EN_AFTER = re.compile(r"\s+(?:(?:is|are)\s+(?:exempt(?:ed)?|excused|optional|not\s+(?:required|needed|"
                                    r"included))|excluded|(?:does|do)(?:n'?t|\s+not)\s+(?:count|need|have\s+to)|"
                                    r"can\s+skip)(?![A-Za-z])", re.I)
# a shift joined to another time word (「白天和夜班」, 「下班後和夜班」, "the night shift and weekends"): more than one
# window, which the shift alone would quietly narrow (round 11)
TIME_WORD_ZH = (r"(?:白天|日間|日间|白日|晚上|夜晚|夜裡|夜里|夜間|夜间|半夜|深夜|凌晨|早上|上午|中午|下午|傍晚|"
                r"下班[後后]|下班以[後后]|假日|週末|周末)")
SHIFT_AND_ZH_BEFORE = re.compile(TIME_WORD_ZH + r"\s*(?:[和與与跟及或、,，/]|還有|还有|以及)\s*$")
SHIFT_AND_ZH_AFTER = re.compile(r"\s*(?:[和與与跟及或、/]|還有|还有|以及)\s*" + TIME_WORD_ZH + r"(?!班)")
TIME_WORD_EN = (r"(?:daytime|days|day|nights|night|evenings|evening|mornings|morning|afternoons|afternoon|weekends|"
                r"weekend|after\s+hours|after\s+work|overnight)")
SHIFT_AND_EN_BEFORE = re.compile(r"(?<![A-Za-z])" + TIME_WORD_EN + r"\s*(?:,|and|or|&|/|plus)\s+(?:during\s+|on\s+|in\s+)?"
                                 r"(?:the\s+)?$", re.I)
SHIFT_AND_EN_AFTER = re.compile(r"\s*,?\s*(?:and|or|&|/|plus)\s+(?:during\s+|on\s+|in\s+|at\s+)?(?:the\s+)?" + TIME_WORD_EN
                                + r"(?![A-Za-z])(?![\s-]*shifts?)", re.I)


# A configured name right after one of these is part of another shift word: 小夜班 / 大夜班 / 深夜班 / 午夜班 / 半夜班,
# "late night shift" / "overnight shift" (reported below unless the site has that name)
SHIFT_OTHER_ZH_BEFORE = ("大", "小", "深", "午", "半")
SHIFT_OTHER_EN_BEFORE = re.compile(r"(?:late|early|graveyard|over)[\s-]*$", re.I)


def _shift_name_pattern(name: str) -> tuple[str, bool]:
    """(regex, latin) for a shift name as _shift_window looks for it: matched as zone names are, an English name only as
    whole words and plural allowed ("night shifts")."""
    pat = _name_pattern(name)
    latin = re.search(r"[A-Za-z]$", name) is not None
    if re.match(r"[A-Za-z0-9]", name):
        pat = r"(?<![A-Za-z0-9])" + pat
    if re.search(r"[A-Za-z0-9]$", name):
        pat += (r"s?" if latin else "") + r"(?![A-Za-z0-9])"
    if name.endswith("班"):
        # as for the shift words above: 夜班長 is a person, 早班機 a flight, 中班表 a roster (and 其中班長 holds 中班)
        pat += r"(?![表长長级級机機])"
    return pat, latin


def shift_name_in(name: str, text: str) -> bool:
    """Would the parser find the shift name `name` in `text`?  (B12: the checks on shift names use the same matching.)"""
    name, text = str(name or "").strip(), str(text or "").strip()
    if not name or not text:
        return False
    return re.search(_shift_name_pattern(name)[0], _fold(_norm(text)), re.I) is not None


def _shift_window(text: str, shifts: list[dict] | None) -> dict | None:
    """What a shift the sentence names says about the time ("夜班", "on the night shift"): {"start", "end"} of that
    shift, {"shift_error": (kind, words)} when it cannot be used, or None.  `shifts` are the site's, in the format of
    docs/INTERFACES.md section 2 (sayguard.shifts.shifts_of); None (the parser before B12) looks for none.

    `text` must have the zone and camera names blanked out already (_without_scope_names): a zone called 夜班區 or a
    shift called 大門 does not make a rule about that zone a night-shift rule.  Names are matched as zone names are
    (folded to simplified, full-width and spacing as typed); an English name only as whole words, plural allowed ("night
    shifts"), so "Day shift" is not found in "Monday shift".  A name right after 大 or 小 (夜班 in 小夜班) does not
    count: that is another shift word, reported below unless the site has it.  Names of two shifts never overlap
    otherwise (sayguard.shifts.check_shifts).  A name as part of a person or group ("夜班主管", "the night shift
    supervisor") or as another thing (早班車) names who or what, not when: it gives no window and no problem.
    kind "recipient": the shift as who gets the alert ("通知夜班", "tell the night shift"): a rule cannot choose that yet,
    and the owner may have meant the shift's hours;
    kind "edge": a shift name used as the start or end of a time ("夜班結束後", "早班下班後", "下夜班", "after the night
    shift", "once the day shift is over");
    kind "not": a shift left out ("除了夜班以外", "非夜班", "沒有夜班的時候", "except on the night shift");
    for both kinds also the catch-all SHIFT_CUE_* ("夜班例外", "早班上班前", "the night shift is exempt");
    kind "and": the shift joined to another time word ("白天和夜班", "下班後和夜班", "the night shift and weekends");
    kind "several": two or more shifts ("早班和中班", "日夜班", "早中班", "the day and evening shifts"): a rule has one
    time window;
    kind "unknown": a shift word the site does not have (小夜班 when only 早班, 中班 and 夜班 are defined)."""
    if shifts is None:
        return None
    ftext = _fold(text)
    own = [_fold(_norm(str(n))) for s in shifts if isinstance(s, dict) and isinstance(s.get("name"), dict)
           for n in s["name"].values() if n]
    pair = SHIFT_PAIR_EN.search(ftext) or next((m for m in SHIFT_PAIR_ZH.finditer(ftext)
                                                 if m[1] != m[2] and m[1] + m[2] != "白日"
                                                 and not any(m.group(0) in n for n in own)), None)
    if pair:
        return {"shift_error": ("several", pair.group(0).strip())}
    hits: list[tuple[int, int, dict, tuple[int, int]]] = []
    for s in shifts:
        if not isinstance(s, dict) or not s.get("start") or not s.get("end"):
            continue
        names = s.get("name") if isinstance(s.get("name"), dict) else {}
        for n in (names.get("zh"), names.get("en")):
            n = str(n or "").strip()
            if not n:
                continue
            pat, latin = _shift_name_pattern(n)
            for m in re.finditer(pat, ftext, re.I):
                before, after = ftext[max(0, m.start() - SHIFT_SCAN):m.start()], ftext[m.end():m.end() + SHIFT_SCAN]
                offset = m.start() - len(before)            # where `before` starts in ftext
                if (not latin and before[-1:] in SHIFT_OTHER_ZH_BEFORE) or (latin and SHIFT_OTHER_EN_BEFORE.search(before)):
                    continue                        # 小夜班 / 深夜班 / "late night shift": another shift word, below
                # 「通知夜班」, "tell the night shift": a rule cannot pick who gets the alert yet (C6, #41), and the words
                # may also mean the shift's hours: the owner decides on the card (a time problem)
                notify = SHIFT_ROLE_ZH_BEFORE.search(before) or SHIFT_ROLE_EN_BEFORE.search(before)
                if notify:
                    return {"shift_error": ("recipient", ftext[offset + notify.start():m.end()].strip())}
                if SHIFT_ROLE_ZH_AFTER.match(after) or SHIFT_ROLE_EN_AFTER.match(after):
                    hits.append((m.start(), 0, None, m.span()))     # who or what, not when: blanked, no window
                    continue

                def words(pre: re.Match | None, post: re.Match | None, extra_before: int = 0) -> str:
                    start = offset + pre.start() if pre else m.start() - extra_before
                    return ftext[start:m.end() + (post.end() if post else 0)].strip()
                not_pre = SHIFT_NOT_ZH_BEFORE.search(before) or SHIFT_NOT_EN_BEFORE.search(before)
                not_post = SHIFT_NOT_ZH_AFTER.match(after)
                if not_pre or not_post:
                    return {"shift_error": ("not", words(not_pre, not_post))}
                off = not latin and SHIFT_EDGE_ZH_OFF.search(before) is not None
                edge = SHIFT_EDGE_ZH_AFTER.match(after) or SHIFT_EDGE_EN_AFTER.match(after)
                pre = SHIFT_EDGE_EN_BEFORE.search(before)
                if off or edge or pre:
                    return {"shift_error": ("edge", words(pre, edge, 1 if off else 0))}
                # another time word joined to the shift: more than one window
                both_pre = SHIFT_AND_ZH_BEFORE.search(before) or SHIFT_AND_EN_BEFORE.search(before)
                both_post = SHIFT_AND_ZH_AFTER.match(after) or SHIFT_AND_EN_AFTER.match(after)
                if both_pre or both_post:
                    return {"shift_error": ("and", words(both_pre, both_post))}

                def quoted(a: int, b: int) -> str:
                    # where a zone or camera name was blanked out, "…" instead of a gap (Chinese has no spaces of its
                    # own; in English a blanked name leaves two or more)
                    w = ftext[max(a, 0):b].strip()
                    return re.sub(r"\s{2,}", " … ", w) if latin else re.sub(r"\s+", "…", w)
                # the catch-all for wordings the lists above miss (SHIFT_CUE_*)
                if latin:
                    clause = re.split(r"[,;.!?]", before)[-1]
                    cue = SHIFT_CUE_NOT_EN.search(clause)
                    if cue:
                        return {"shift_error": ("not", quoted(m.start() - len(clause) + cue.start(), m.end()))}
                    cue = SHIFT_CUE_NOT_EN_AFTER.match(after)
                    if cue:
                        return {"shift_error": ("not", quoted(m.start(), m.end() + cue.end()))}
                    # an end time in the same clause ("a.m." has dots, so only , ; ! ? end a clause here)
                    pre_clause = re.split(r"[,;!?]", before)[-1]
                    cue = SHIFT_CUE_EDGE_EN.search(pre_clause)
                    if cue:
                        return {"shift_error": ("edge", quoted(m.start() - len(pre_clause) + cue.start(), m.end()))}
                    cue = SHIFT_CUE_EDGE_EN.search(re.split(r"[,;!?]", after)[0])
                    if cue:
                        return {"shift_error": ("edge", quoted(m.start(), m.end() + cue.end()))}
                else:
                    seg = re.split(r"[，,。.!！?？；;]", after, maxsplit=1)[0]
                    near = re.split(r"\s", seg, maxsplit=1)[0][:SHIFT_CUE_SPAN_NEAR]
                    for kind, rx, part in (("not", SHIFT_CUE_NOT_ZH, seg[:SHIFT_CUE_SPAN]),
                                           ("not", SHIFT_CUE_NOT_ZH_NEAR, near),
                                           ("edge", SHIFT_CUE_EDGE_ZH, seg[:SHIFT_CUE_SPAN]),
                                           ("edge", SHIFT_CUE_EDGE_ZH_NEAR, near)):
                        cue = rx.search(part)
                        if cue:
                            return {"shift_error": (kind, quoted(m.start(), m.end() + cue.end()))}
                hits.append((m.start(), -(m.end() - m.start()), s, m.span()))
    rest = ftext
    for _, _, _, (a, b) in hits:
        rest = rest[:a] + " " * (b - a) + rest[b:]
    unknown = [m.group(0) for pat in (SHIFT_WORD_ZH, SHIFT_WORD_EN) for m in pat.finditer(rest)
               if not (SHIFT_ROLE_ZH_AFTER.match(rest[m.end():]) or SHIFT_ROLE_EN_AFTER.match(rest[m.end():]))]
    if unknown:
        return {"shift_error": ("unknown", unknown[0].strip())}
    named: list[dict] = []
    for h in sorted(hits, key=lambda h: (h[0], h[1])):
        if h[2] is not None and not any(h[2] is s for s in named):
            named.append(h[2])
    if not named:
        return None
    if len(named) > 1:
        def label(s: dict) -> str:
            n = s.get("name") if isinstance(s.get("name"), dict) else {}
            return str(n.get("zh") if _is_zh(text) and n.get("zh") else n.get("en") or n.get("zh") or s.get("id", ""))
        return {"shift_error": ("several", ("、" if _is_zh(text) else ", ").join(label(s) for s in named))}
    s = named[0]
    return {"start": s["start"], "end": s["end"]}


def _time_window(text: str, shifts: list[dict] | None = None, scope_free: str | None = None) -> dict | None:
    """scope_free: the text with the zone and camera names blanked out, where shift names are looked for (B12).

    A clock time the sentence states wins over a shift name, unless its hour could be morning or evening (1 to 12 with
    no 晚上 / 早上 / am / pm) and it starts outside that shift (「夜班10點以後」 read as 10:00): then a time problem
    (kind "clash"), as nothing tells which the owner meant.  A time said plainly wins even outside the shift
    (「夜班晚上9點到早上6點」, review round 13).  An open
    end inside the shift (「早班10點以後」, "on the day shift after 10 am") ends with the shift, not at 06:00 (review
    round 12).  A shift left out next to a clock time is still a time problem, and so is any shift problem but who
    gets the alert when the hour could be morning or evening (review round 16)."""
    clock = _clock_window(text)
    if clock is not None:
        win, said, open_end = clock
        if shifts is not None and "start" in win:
            # the clock words blanked out first: 「中班5點以後」 is no edge of the shift
            sf = _fold(text if scope_free is None else scope_free).replace(_fold(said), " ", 1)
            shift = _shift_window(sf, shifts)
            if shift and "start" in shift and not _starts_inside(win["start"], shift) and _ambiguous_hour(win, said):
                name = next((str(n) for s in shifts if isinstance(s, dict) and s.get("start") == shift["start"]
                             and s.get("end") == shift["end"] and isinstance(s.get("name"), dict)
                             for n in (s["name"].get("zh") if _is_zh(text) else s["name"].get("en"),
                                       s["name"].get("en"), s["name"].get("zh")) if n), "")
                return {"shift_error": ("clash", f"{name} {said.strip()}".strip())}
            if shift and "start" in shift and open_end and _starts_inside(win["start"], shift):
                return {"start": win["start"], "end": shift["end"]}
            # a shift that cannot be used, next to a clock time (review round 16): leaving a shift out is reported
            # whatever the clock says (「晚上8點以後…，夜班除外」 would cover the night shift it leaves out), and with an
            # hour that could be morning or evening every kind is (「早班和中班10點以後」), but who gets the alert
            # (「通知夜班，晚上11點以後」), as the clock says the time
            if shift and "shift_error" in shift:
                kind = shift["shift_error"][0]
                if kind == "not" or (kind != "recipient" and _ambiguous_hour(win, said)):
                    return shift
        return win
    # a shift the site defined (B12): after the clock times the sentence states, before the general words below
    shift = _shift_window(text if scope_free is None else scope_free, shifts)
    if shift:
        return shift
    if _has(r"下班後|下班后|after hours|after work", text):
        return {"start": "18:00", "end": "07:00"}
    if _has(r"半夜|深夜|夜間|夜间|overnight|at night", text):
        return {"start": "22:00", "end": "06:00"}
    return None


def _ambiguous_hour(win: dict, said: str) -> bool:
    """Could the start hour be morning or evening?  1 to 12 with no 晚上 / 早上 / 下午 / 凌晨 / am / pm said (「10點」,
    "after 10"); not 22點, 0點 or "10 pm"."""
    h = int(win["start"].split(":")[0])
    plain = re.search(rf"晚上|夜間|夜间|下午|早上|上午|凌晨|中午|傍晚|{AMPM}", said, re.I)
    return 1 <= h <= 12 and not plain


def _starts_inside(start: str, shift: dict) -> bool:
    """Does a window starting at `start` ("HH:MM") start inside the shift (its end not included; past midnight too)?"""
    def mins(v: str) -> int:
        h, m = v.split(":")
        return int(h) * 60 + int(m)
    s, a, b = mins(start), mins(shift["start"]), mins(shift["end"]) % 1440
    return a <= s < b if a < b else (s >= a or s < b)


def _clock_window(text: str) -> tuple[dict, str, bool] | None:
    """(window or {"error": ...}, the words that gave it, whether its end is only the 06:00 default of "N點以後" /
    "after N") for a clock time the sentence states, or None."""
    def to24(h: int, ctx: str) -> int:
        if re.search(r"晚上|夜", ctx) and h == 12:   # 晚上12點 is midnight, not noon
            return 0
        if re.search(PM, ctx, re.I) and h < 12:
            return h + 12
        if re.search(r"凌晨|早上|上午|am|a\.m\.", ctx, re.I) and h == 12:
            return 0
        return h
    tod = r"(?:晚上|夜間|夜间|下午|早上|上午|凌晨)?"
    # "and" separates the two ends only after "between" ("between 10pm and 6am", "between 22:00 and 06:00")
    m = re.search(rf"(?P<btw>\bbetween\s+)?(?P<p1>{tod})\s*(?P<h1>\d{{1,2}})(?:[:：點点時时](?P<m1>\d{{2}}|半)?)?\s*"
                  rf"(?P<a1>{AMPM})?\s*(?:到|至|~|-|–|until|to|(?(btw)and|(?!)))\s*"
                  rf"(?P<p2>{tod})\s*(?P<h2>\d{{1,2}})(?:[:：點点時时](?P<m2>\d{{2}}|半)?)?\s*(?P<a2>{AMPM})?",
                  text, re.I)
    if m and (m["a1"] or m["a2"] or re.search(r"[點点時时:]", m.group(0))):
        # each end uses its own am/pm word; a bare hour borrows the other end's afternoon/evening
        # word only when that keeps the range in order ("1 to 5pm", "下午1點到5點", not "10 to 6pm")
        h1, h2 = int(m["h1"]), int(m["h2"])
        if _bad_clock(h1, m["m1"]) or _bad_clock(h2, m["m2"]):
            return {"error": m.group(0).strip()}, m.group(0), False
        c1, c2 = m["p1"] + _ampm(m["a1"]), m["p2"] + _ampm(m["a2"])
        if h1 < h2 and not c1 and re.search(PM, c2, re.I):
            c1 = c2
        if h1 < h2 and not c2 and re.search(PM, c1, re.I):
            c2 = c1
        h1, h2 = to24(h1, c1), to24(h2, c2)
        mm1 = 30 if m["m1"] == "半" else int(m["m1"] or 0)
        mm2 = 30 if m["m2"] == "半" else int(m["m2"] or 0)
        return {"start": f"{h1 % 24:02d}:{mm1:02d}", "end": f"{h2 % 24:02d}:{mm2:02d}"}, m.group(0), False
    m = re.search(r"((?:晚上|夜間|夜间|下午|早上|上午|凌晨)?)\s*(\d{1,2})\s*(?:[:：點点時时](\d{2}|半)?)\s*(?:以後|之後|以后|之后|後|后)", text)
    if not m:
        m2 = re.search(rf"after\s+(\d{{1,2}})(?::(\d{{2}}))?\s*({AMPM})?", text, re.I)
        if m2:
            if _bad_clock(int(m2.group(1)), m2.group(2)):
                return {"error": m2.group(0).strip()}, m2.group(0), False
            h = to24(int(m2.group(1)), _ampm(m2.group(3)))
            return {"start": f"{h % 24:02d}:{int(m2.group(2) or 0):02d}", "end": "06:00"}, m2.group(0), True
    if m:
        if _bad_clock(int(m.group(2)), m.group(3)):
            return {"error": m.group(0).strip()}, m.group(0), False
        h = to24(int(m.group(2)), m.group(1))
        mm = 30 if m.group(3) == "半" else int(m.group(3) or 0)
        return {"start": f"{h % 24:02d}:{mm:02d}", "end": "06:00"}, m.group(0), True
    return None


def _bad_clock(h: int, mm: str | None) -> bool:
    """An hour/minute that is no time of day (25點, 99點以後, 10:75): reported, never wrapped round."""
    m = 30 if mm == "半" else int(mm or 0)
    return not (0 <= h <= 24 and 0 <= m < 60) or (h == 24 and m)


def _without_scope_names(text: str, cameras: list[dict], zones: dict[str, dict]) -> str:
    """The text with zone and camera display names blanked out: "the forklift aisle" names a
    place, not an object, so it must not make the rule a forklift rule."""
    out = _fold(text)
    names = [n for z in zones.values() for n in (z.get("en", ""), z.get("zh", ""))] + [c.get("name", "") for c in cameras]
    for n in sorted((n for n in names if n), key=len, reverse=True):
        out = re.sub(_name_pattern(n), " ", out, flags=re.I)
    return out


# "B區", "3區", "zone B", "area 2": a zone label left over once the configured zone names are blanked
# out names a zone this site does not have.  Not labels: 這一區 / 任一區 / 其中一區 (quantifiers), and
# "the dock area 30 seconds" / "the danger zone 2 m" / "the area a forklift..." (a quantity or an article)
ZONE_LIKE_ZH = re.compile(r"(?<![A-Za-z0-9这這那每哪整同任何另某其中單单唯])"
                          r"([A-Za-z]|\d{1,2}|[一二三四五六七八九十]{1,3})[区區](?!域)")
ZONE_LIKE_EN = re.compile(r"(?<![A-Za-z])(?:[Zz]one|[Aa]rea|ZONE|AREA)\s+([A-Z]|[b-hj-z]|\d{1,2})(?![A-Za-z0-9])"
                          r"(?!\s*(?:m\b|metres?|meters?|seconds?|secs?\b|minutes?|mins?\b|hours?|people|persons?|workers?|%))")
# numbered places ("3號走道", "aisle 3", "door two"): left over after the configured names are blanked
# out, they name an aisle or door this site does not have (or did not name as a zone)
PLACE_LIKE_ZH = re.compile(rf"\d{{1,2}}\s*[號号]\s*(?:{PLACE_NOUN_ZH})")
EN_NUMBER_WORD = r"one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
PLACE_LIKE_EN = re.compile(rf"\b(?:aisle|door|dock|gate|bay|lane|row|exit)\s+(?:no\.?\s*)?(?:\d{{1,2}}|(?-i:[A-Z])|{EN_NUMBER_WORD})\b"
                           r"(?!\s*(?:m\b|metres?|meters?|seconds?|secs?\b|minutes?|mins?\b|hours?|people|persons?|workers?|%))",
                           re.I)


def unknown_zones(text: str, cameras: list[dict], zones: dict[str, dict]) -> list[str]:
    """Zone labels and numbered places the sentence names that match no configured zone, as written."""
    rest = _without_scope_names(_norm(text), cameras, zones)
    found = [(m.start(), _to_traditional(m.group(0))) for m in ZONE_LIKE_ZH.finditer(rest)]
    found += [(m.start(), _to_traditional(re.sub(r"\s+", "", m.group(0)))) for m in PLACE_LIKE_ZH.finditer(rest)]
    found += [(m.start(), m.group(0).strip()) for m in ZONE_LIKE_EN.finditer(rest)]
    found += [(m.start(), m.group(0).strip()) for m in PLACE_LIKE_EN.finditer(rest)]
    out: list[str] = []
    for _, name in sorted(found):
        if name not in out:
            out.append(name)
    return out


def unknown_cameras(text: str, cameras: list[dict], zones: dict[str, dict]) -> list[str]:
    """Camera numbers the sentence names that are not configured ("camera 15" on a 10-camera site)."""
    ftext = _fold(_norm(text))
    for zid, names in zones.items():
        for c in (names.get("en", ""), names.get("zh", "")):
            if c:
                ftext = re.sub(_name_pattern(c), " ", ftext, flags=re.I)
    ids = {c["id"] for c in cameras}
    return list(dict.fromkeys(cid for cid in _camera_numbers(ftext) if cid not in ids))


def unknown_zone_problems(text: str, cameras: list[dict], zones: dict[str, dict]) -> list[str]:
    """A rule must not quietly drop a place or camera the officer named and watch the whole site instead."""
    missing = unknown_zones(text, cameras, zones)
    missing_cams = unknown_cameras(text, cameras, zones)
    zh = _is_zh(text)
    out = []
    if missing:
        names = [z.get("zh" if zh else "en") or zid for zid, z in zones.items()]
        out.append(f"這個場地沒有「{'、'.join(missing)}」；可用的區域：{'、'.join(names)}" if zh else
                   f"This site has no zone called {', '.join(repr(m) for m in missing)}; zones here: {', '.join(names)}")
    if missing_cams:
        nums = [str(int(c[3:])) for c in missing_cams]
        have = ", ".join(c["id"] for c in cameras)
        out.append(f"這個場地沒有{'、'.join(n + '號' for n in nums)}攝影機；攝影機：{have}" if zh else
                   f"This site has no camera {', '.join(nums)}; cameras here: {have}")
    return out


def extract(text: str, cameras: list[dict], zones: dict[str, dict], shifts: list[dict] | None = None) -> Evidence:
    t = _norm(text)
    ev = Evidence()
    ev.cameras, ev.zones = _match_scope(t, cameras, zones)
    t_obj = _without_scope_names(t, cameras, zones)
    obj = next(((en, pat) for pat, en, _ in OBJECTS if _has(pat, t_obj)), None)
    dist = re.search(DISTANCE, t, re.I)
    count = re.search(PERSON_COUNT, t, re.I)
    atleast = None if count else re.search(PERSON_ATLEAST, t, re.I)
    if obj and dist and _has(NEAR, t):
        ev.type, ev.object, ev.threshold = "object_near_person", obj[0], float(dist.group(1))
    elif count:
        ev.type, ev.threshold = "person_count_over", float(count.group(1))
    elif atleast:
        ev.type, ev.threshold = "person_count_over", float(next(g for g in atleast.groups() if g)) - 1
    elif _has(HELMET, t):
        ev.type = "no_helmet"
    elif obj and _has(APPEAR, t):
        ev.type, ev.object = "object_present", obj[0]
    elif _has(NO_ENTRY, t) or (_has(PRESENT_PERSON, t) and _has(ENTER, t)):
        ev.type = "person_present"
    elif obj:
        ev.type, ev.object = "object_present", obj[0]
    if obj and ev.type in ("object_present", "object_near_person"):
        ev.object = obj[0]
    tw = _time_window(t, shifts, scope_free=t_obj)
    if tw and "error" in tw:
        ev.time_error, tw = tw["error"], None
    elif tw and "shift_error" in tw:
        ev.shift_error, tw = tw["shift_error"], None
    ev.time_window = tw
    d = re.search(r"(?:超過|超过|持續|持续|連續|连续|for|over|more than|longer than)\s*(\d+(?:\.\d+)?)\s*"
                  r"(?:(?P<min>分鐘|分钟|minutes?|mins?\b)|秒|s\b|sec|seconds?)", t, re.I)
    if d is None:
        d = re.search(r"(?:at least\s*)?(\d+(?:\.\d+)?)\s*(?:(?P<min>分鐘|分钟|minutes?|mins?\b)|秒|seconds?)\s*(?:以上|或以上|or (?:more|longer))",
                      t, re.I) or re.search(r"at least\s*(\d+(?:\.\d+)?)\s*(?:(?P<min>minutes?|mins?\b)|seconds?|secs?\b)", t, re.I)
    if d:
        ev.min_duration_s = float(d.group(1)) * (60 if d["min"] else 1)
    if _has(HIGH, t):
        ev.severity = "high"
    elif _has(LOW, t):
        ev.severity = "low"
    return ev


def _default_text(ev: Evidence, zh: bool, zones: dict[str, dict],
                  cameras: list[dict] | None = None) -> tuple[str, str]:
    where_zh = "、".join(zones.get(z, {}).get("zh", z) for z in ev.zones) or ""
    where_en = ", ".join(zones.get(z, {}).get("en", z) for z in ev.zones) or ""
    if not ev.zones and ev.cameras and "*" not in ev.cameras:
        names = {c["id"]: c.get("name") or c["id"] for c in cameras or []}
        where_zh = "、".join(names.get(c, c) for c in ev.cameras)
        where_en = ", ".join(names.get(c, c) for c in ev.cameras)
    objzh = ZH_OBJ.get(ev.object or "", ev.object or "")
    n = int(ev.threshold) if ev.threshold is not None and ev.threshold == int(ev.threshold) else ev.threshold
    if zh:
        msg = {
            "no_helmet": "未戴安全帽",
            "person_present": f"{where_zh or '管制區'}有人進入",
            "person_count_over": f"人數超過 {n} 人",
            "object_present": f"偵測到{objzh}",
            "object_near_person": f"有人在{objzh} {n} 公尺內",
        }.get(ev.type or "", "安全規則觸發")
        name = (f"{where_zh} " if where_zh else "") + msg
    else:
        msg = {
            "no_helmet": "No hard hat",
            "person_present": f"Person in {where_en or 'restricted area'}",
            "person_count_over": f"More than {n} people",
            "object_present": f"{(ev.object or 'object').replace('_', ' ').capitalize()} detected",
            "object_near_person": f"Person within {n} m of {(ev.object or 'object').replace('_', ' ')}",
        }.get(ev.type or "", "Safety rule triggered")
        name = (f"{where_en}: " if where_en else "") + msg
    return name.strip(), msg


def rule_from_evidence(text: str, ev: Evidence, zones: dict[str, dict],
                       cameras: list[dict] | None = None) -> dict[str, Any]:
    name, msg = _default_text(ev, _is_zh(text), zones, cameras)
    d: dict[str, Any] = {
        "name": name, "type": ev.type, "cameras": ev.cameras or ["*"], "zones": ev.zones,
        "object": ev.object, "threshold": ev.threshold, "time_window": ev.time_window,
        "severity": ev.severity or ("high" if ev.type in ("no_helmet", "object_near_person") else "medium"),
        "message": msg, "source_text": text,
    }
    if ev.min_duration_s is not None:
        d["min_duration_s"] = ev.min_duration_s
    elif ev.type in ("person_present", "object_present"):
        d["min_duration_s"] = 1.0
    return d


# ---------------------------------------------------------------- LLM side
LLM_FIELDS = ["name", "type", "cameras", "zones", "object", "threshold", "time_window",
              "min_duration_s", "severity", "message"]


def llm_schema() -> dict:
    schema = Rule.model_json_schema()
    props = {k: v for k, v in schema["properties"].items() if k in LLM_FIELDS}
    out = {"type": "object", "properties": props, "required": ["name", "type", "message"]}
    if "$defs" in schema:
        out["$defs"] = schema["$defs"]
    return out


def llm_prompt(text: str, cameras: list[dict], zones: dict[str, dict]) -> list[dict]:
    cams = "\n".join(f'- {c["id"]}: "{c["name"]}" (zone {c["zone"]})' for c in cameras)
    zs = "\n".join(f'- {z}: {n.get("en", "")} / {n.get("zh", "")}' for z, n in zones.items())
    types = "\n".join(f"- {k}: alert when {v}" for k, v in RULE_TYPES.items())
    sys = (
        "You turn a safety rule spoken by a site manager into one JSON object.\n"
        f"Rule types:\n{types}\n\nCameras:\n{cams}\n\nZones:\n{zs}\n\n"
        "Fields: name (short title), type, cameras (ids or [\"*\"]), zones (zone ids, may be empty), "
        "object (English noun for object_* types, e.g. forklift), threshold (people count or metres), "
        "time_window ({start,end} HH:MM 24h, or null), min_duration_s, severity (low|medium|high), "
        "message (alert text in the user's language).\nReply with JSON only."
    )
    ex_user = "B區超過3個人就提醒我"
    ex_out = {"name": "B區人數上限", "type": "person_count_over", "cameras": ["*"], "zones": ["zone_b"],
              "object": None, "threshold": 3, "time_window": None, "min_duration_s": 2,
              "severity": "medium", "message": "B區人數超過 3 人"}
    ex2_user = "Warn me immediately if anyone is within 3 metres of a forklift in the warehouse"
    ex2_out = {"name": "Forklift proximity", "type": "object_near_person", "cameras": ["*"], "zones": ["warehouse"],
               "object": "forklift", "threshold": 3, "time_window": None, "min_duration_s": 1,
               "severity": "high", "message": "Person within 3 m of a forklift"}
    return [
        {"role": "system", "content": sys},
        {"role": "user", "content": ex_user},
        {"role": "assistant", "content": json.dumps(ex_out, ensure_ascii=False)},
        {"role": "user", "content": ex2_user},
        {"role": "assistant", "content": json.dumps(ex2_out, ensure_ascii=False)},
        {"role": "user", "content": text},
    ]


def _clean_llm(d: dict, cameras: list[dict], zones: dict[str, dict]) -> dict:
    ids = {c["id"] for c in cameras}
    names = {c["name"].lower(): c["id"] for c in cameras}
    cams = []
    for c in d.get("cameras") or []:
        c = str(c)
        if c == "*" or c in ids:
            cams.append(c)
        elif c.lower() in names:
            cams.append(names[c.lower()])
    d["cameras"] = cams or ["*"]
    zrev = {}
    for z, n in zones.items():
        for k in (z, n.get("en", ""), n.get("zh", "")):
            if k:
                zrev[k.lower()] = z
    d["zones"] = [zrev[str(z).lower()] for z in d.get("zones") or [] if str(z).lower() in zrev]
    obj = d.get("object")
    if obj and _is_zh(str(obj)):
        hit = next((en for pat, en, _ in OBJECTS if _has(pat, str(obj))), None)
        d["object"] = hit
    if d.get("type") not in RULE_TYPES:
        d["type"] = None
    # a backend that ignores the JSON schema (e.g. "threshold": "three") must not crash the parse
    for k in ("threshold", "min_duration_s"):
        d[k] = _non_negative(d.get(k))
    return {k: v for k, v in d.items() if k in LLM_FIELDS}


def _non_negative(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f >= 0 else None


@dataclass
class ParseResult:
    rule: Rule | None
    parser: str                      # "llm+check" | "rules" | "failed"
    notes: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    # B12: the problems (also in `problems`) that only concern the time: picking a time on the card settles them
    time_problems: list[str] = field(default_factory=list)


def parse(text: str, cameras: list[dict], zones: dict[str, dict], llm=None,
          supported_objects: set[str] | None = None, shifts: list[dict] | None = None) -> ParseResult:
    """shifts: the site's shifts (sayguard.shifts.shifts_of), so a spoken 「夜班」 is that shift's time window; a clock
    time the sentence states still wins.  None: no shift names are looked for (as before B12)."""
    ev = extract(text, cameras, zones, shifts)
    base = rule_from_evidence(text, ev, zones, cameras)
    notes: list[str] = []
    data, parser = None, "rules"
    if llm is not None:
        try:
            raw = llm.chat(llm_prompt(text, cameras, zones), fmt=llm_schema(), temperature=0.0, max_tokens=300)
            data = _clean_llm(json.loads(raw), cameras, zones)
            parser = "llm+check"
        except Exception as e:  # LLM down, timeout, bad JSON -> deterministic path
            notes.append(f"LLM unavailable ({type(e).__name__}); used the rule extractor")
            data = None
    if data is None:
        data = dict(base)
    else:
        # explicit evidence wins over the LLM where they disagree
        for key in ("type", "object", "threshold", "time_window", "min_duration_s", "severity"):
            v = getattr(ev, key)
            if v is not None and data.get(key) != v:
                if data.get(key) is not None:
                    notes.append(f"{key}: sentence says {v!r}, LLM said {data.get(key)!r} -> using {v!r}")
                data[key] = v
        if ev.cameras:
            data["cameras"] = ev.cameras
        elif ev.zones and data.get("cameras") not in (None, [], ["*"]):
            # a zone was named and no camera: the zone is the scope, not a camera the LLM guessed
            notes.append(f"cameras: sentence names a zone and no camera, LLM said {data['cameras']!r} -> using every camera")
            data["cameras"] = ["*"]
        if ev.zones:
            data["zones"] = ev.zones
        for key in ("name", "message"):
            if not data.get(key):
                data[key] = base[key]
        if data.get("type") != ev.type and ev.type is None and data.get("type") is None:
            data["type"] = base["type"]
        data["source_text"] = text
        if "min_duration_s" not in data or data["min_duration_s"] is None:
            data["min_duration_s"] = base.get("min_duration_s", 2.0)
        _sanitise(data, ev, text, zones, notes, cameras)
    if not data.get("type"):
        return ParseResult(None, "failed", notes, ["could not tell what to watch for"])
    data = {k: v for k, v in data.items() if v is not None or k in ("object", "threshold", "time_window")}
    try:
        rule = Rule(**data)
    except Exception as e:
        if parser == "llm+check" and base.get("type"):
            # a malformed LLM field (e.g. time_window "22:00-06:00") must not sink a sentence the extractor understood
            res = parse(text, cameras, zones, llm=None, supported_objects=supported_objects, shifts=shifts)
            res.notes[:0] = notes + [f"LLM output was not a valid rule ({type(e).__name__}); used the rule extractor"]
            return res
        return ParseResult(None, "failed", notes, [f"invalid rule: {e}"])
    timing = time_problems(ev, text) + shift_problems(ev, text, shifts)
    return ParseResult(rule, parser, notes, rule.check_complete() + scope_problems(rule, cameras)
                       + unknown_zone_problems(text, cameras, zones) + timing
                       + object_problems(rule, text, supported_objects=supported_objects), timing)


def object_problems(rule: Rule, text: str, *,
                    supported_objects: set[str] | None = None) -> list[str]:
    """Flag object rules when open-vocabulary detection is unavailable and the object
    is not in supported_objects."""
    if not rule.object or rule.type not in USES_OBJECT:
        return []

    from ..detectors.open_vocab import is_available as is_ov_available
    from .model import detector_labels, canon_label, SITE_CLASSES

    obj = canon_label(rule.object)
    if supported_objects is not None:
        labels = detector_labels(obj)
        if any(lbl in supported_objects for lbl in labels):
            return []
        return ["這台設備還不支援這種物件" if _is_zh(text) else "this device does not support this object yet"]

    if is_ov_available():
        return []
    # no detector was named by the caller and there is no open vocabulary: only the site detector's own classes work
    if any(lbl in SITE_CLASSES for lbl in detector_labels(obj)):
        return []
    return ["這台設備還不支援這種物件" if _is_zh(text) else "this device does not support this object yet"]


def time_problems(ev: Evidence, text: str) -> list[str]:
    if not ev.time_error:
        return []
    return [f"「{ev.time_error}」不是有效的時間（0–23 點）" if _is_zh(text) else
            f"{ev.time_error!r} is not a valid time of day (hours 0-23)"]


def shift_problems(ev: Evidence, text: str, shifts: list[dict] | None) -> list[str]:
    """B12: a shift the sentence names that the site does not have, or a shift used as the edge of a time.  Either
    would otherwise give a rule with no time window (all day) or the wrong one; the owner says the times instead."""
    if not ev.shift_error:
        return []
    kind, words = ev.shift_error
    zh = _is_zh(text)
    if zh:
        words = _to_traditional(words)
    if kind == "edge":
        return [f"「{words}」不是一個時段：請直接說時間，例如「早上6點到10點」" if zh else
                f"{words!r} is not a time window: say the times instead, for example 'from 6 am to 10 am'"]
    if kind == "not":
        return [f"「{words}」是把一個班別排除：一條規則只有一個時段，請直接說要看的時間，例如「早上6點到晚上10點」" if zh else
                f"{words!r} leaves a shift out: a rule has one time window, so say the times to watch instead, for "
                f"example 'from 6 am to 10 pm'"]
    if kind == "recipient":
        return [f"「{words}」：規則還不能指定誰收警報（之後在警報設定裡設）；如果是指這個班的時段，請在確認卡上選它" if zh else
                f"{words!r}: a rule cannot choose who gets the alert yet (that comes with the alert settings); if you "
                f"meant the shift's hours, pick the shift on the card"]
    if kind == "several":
        return [f"這句講了不只一個班別（{words}）：一條規則只有一個時段，請分成幾條規則，或直接說時間" if zh else
                f"This names more than one shift ({words}): a rule has one time window, so make one rule per shift or "
                f"say the times instead"]
    if kind == "and":
        return [f"「{words}」講了不只一個時段：一條規則只有一個時段，請分成幾條規則，或直接說時間" if zh else
                f"{words!r} names more than one time: a rule has one time window, so make one rule for each or say the "
                f"times instead"]
    if kind == "clash":
        return [f"「{words}」：說的時間不在這個班別裡，看不出是早上還是晚上：請說清楚（例如加上「晚上」），或在確認卡上選時段"
                if zh else
                f"{words!r}: the time is not inside that shift, so it is not clear whether am or pm was meant: "
                f"say it again with am or pm, or pick a time on the card"]
    names = [((s.get("name") or {}).get("zh" if zh else "en") or (s.get("name") or {}).get("en" if zh else "zh")
              or s.get("id", "")) for s in shifts or [] if isinstance(s, dict)]
    have = ("、" if zh else ", ").join(n for n in names if n) or ("（沒有）" if zh else "(none)")
    return [f"這個場地沒有「{words}」這個班別；班別：{have}" if zh else
            f"This site has no shift called {words!r}; shifts here: {have}"]


USES_THRESHOLD = {"person_count_over", "object_near_person"}
USES_OBJECT = {"object_present", "object_near_person"}


def _sanitise(data: dict, ev: Evidence, text: str, zones: dict[str, dict], notes: list[str],
              cameras: list[dict] | None = None) -> None:
    """Remove what the LLM invented and make the alert text match the final rule.

    Observed with Qwen2.5-1.5B: an all-day 00:00-23:59 window and a threshold on a
    hard-hat rule for sentences that mention neither, alert messages describing a
    different rule type, simplified characters and English/Chinese mix-ups.  The alert
    message is therefore generated from the final fields; the LLM's title is kept only
    when it is in the user's language and does not mangle the names the user said (a Chinese
    title holding an English word the sentence does not contain, such as "北 aisle東" for
    "North Aisle East")."""
    t = data.get("type")
    if t not in USES_THRESHOLD:
        data["threshold"] = None
    if t not in USES_OBJECT:
        data["object"] = None
    if ev.time_window is None and data.get("time_window"):
        notes.append("time_window: the sentence names no time -> dropped the LLM's window")
        data["time_window"] = None
    zh = _is_zh(text)
    final = Evidence(type=t, object=data.get("object"), threshold=data.get("threshold"), zones=data.get("zones") or [],
                     cameras=data.get("cameras") or [])
    name, msg = _default_text(final, zh, zones, cameras)
    data["message"] = msg
    llm_name = str(data.get("name") or "").strip()
    mangled = zh and any(w not in text for w in re.findall(r"[A-Za-z]{2,}", llm_name))
    data["name"] = (_to_traditional(llm_name) if zh else llm_name) if llm_name and _is_zh(llm_name) == zh \
        and len(llm_name) <= 40 and not mangled else name


def scope_problems(rule: Rule, cameras: list[dict]) -> list[str]:
    """A draft whose camera/zone filters select no configured camera could be activated but never fire
    ("cam01 B區..." when cam01 is at the entrance), so it is reported like any other problem."""
    if cameras and not any(rule.covers_any(c["id"], c.get("zones") or [c.get("zone", "")]) for c in cameras):
        return ["no camera matches this scope"]
    return []
