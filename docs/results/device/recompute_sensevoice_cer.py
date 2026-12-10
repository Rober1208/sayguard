"""Recompute the SenseVoice-on-UGen300 character error rates from the published device record.

Run from the repository root:

    python docs/results/device/recompute_sensevoice_cer.py

Inputs: `sensevoice_chip_20261205.jsonl` (one line per clip, as the chip transcribed it) and the reference
sentences in `hailo/sensevoice_sentences.json`. Before comparing, numbers written as words (Chinese or English)
become digits, because SenseVoice writes "five people" as "5 people"; punctuation and spaces are removed.
The calib_* sentences were used to calibrate the quantization; the eval_* sentences were not.
Standard library only.
"""
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]

ZH = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
EN = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
      "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
      "fifty": 50, "sixty": 60}


def _zh_digits(s):
    def conv(m):
        t = m.group(0)
        if t == "十":
            return "10"
        if "十" in t:
            a, _, b = t.partition("十")
            return str((ZH.get(a, 1) if a else 1) * 10 + (ZH.get(b, 0) if b else 0))
        return "".join(str(ZH[c]) for c in t)
    return re.sub(r"[零〇一二兩两三四五六七八九十]+", conv, s)


def normalise(s, lang):
    s = s.lower()
    if lang == "en":
        s = re.sub(r"[a-z]+", lambda m: str(EN[m.group(0)]) if m.group(0) in EN else m.group(0), s)
    return re.sub(r"[\s\W_]+", "", _zh_digits(s))


def edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def main(record=HERE / "sensevoice_chip_20261205.jsonl", sentences=ROOT / "hailo" / "sensevoice_sentences.json"):
    rows = [json.loads(line) for line in open(record, encoding="utf-8") if line.strip()]
    refs = json.load(open(sentences, encoding="utf-8"))
    totals = defaultdict(lambda: [0, 0, 0, 0])          # edits, reference characters, clips, exact
    for r in rows:
        group, _, rest = r["id"].partition("/")         # e.g. "eval_zh/03_yating_100"
        ref = refs[group][int(rest.split("_")[0]) - 1]
        lang = "en" if group.endswith("_en") else "zh"
        a, b = normalise(ref, lang), normalise(r["text"], lang)
        t = totals[(group, r["prompt"])]
        t[0] += edit_distance(a, b)
        t[1] += len(a)
        t[2] += 1
        t[3] += a == b
    print(f"{'sentences':10s} {'language hint':14s} {'clips':>5s} {'CER':>6s} {'exact':>6s}")
    for (group, hint), (edits, chars, clips, exact) in sorted(totals.items()):
        print(f"{group:10s} {hint:14s} {clips:5d} {100 * edits / chars:5.1f}% {exact:6d}")
    print(f"U+FFFD (shown as '?') in {len(rows)} clips: {sum(r['text'].count(chr(0xFFFD)) for r in rows)}")
    print(f"median time per request: {statistics.median(r['s'] for r in rows):.2f} s")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
