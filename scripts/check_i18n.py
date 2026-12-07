"""Checks that the dashboard speaks one language at a time (B13, #40).

- app.js: I18N.en and I18N.zh have the same keys, and no English text has Chinese in it.
- Every literal t("key") and data-i18n="key" (also -placeholder, -aria) exists in both.
- integrations.js, status.js and chiplights.js: their TEXT.en and TEXT.zh have the same keys, English without Chinese.
- No Chinese string in web/*.js outside those tables and OBJ_ZH, and no Chinese text in index.html,
  except what stays Chinese on purpose: the language button 中文, the list separator 、, the full-width ＋,
  and the Mandarin example rules (marked data-ex-lang="zh"; the setup wizard hides them in English).

    python scripts/check_i18n.py          # prints the problems; exit 1 if there are any
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

CJK = re.compile(r"[\u3000-\u303f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]")
ALLOWED = {"中文", "、", "＋"}
# the tables whose Chinese is the translation itself: (file, table name)
TABLES = {"app.js": ("OBJ_ZH", "I18N"), "integrations.js": ("TEXT",), "status.js": ("TEXT",),
          "chiplights.js": ("TEXT",)}


def read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def table_span(src: str, name: str) -> tuple[int, int]:
    """Where `const NAME = {` ... the next `  };` (two spaces in) is in src."""
    start = src.index(f"\n  const {name} = {{\n")
    end = src.index("\n  };\n", start) + len("\n  };\n")
    return start, end


def lang_keys(src: str, lang: str, span: tuple[int, int]) -> dict[str, str]:
    """{key: the rest of its line} of the `lang: {` block inside span (one or more "key: value," per line)."""
    body = src[span[0]:span[1]]
    start = body.index(f"\n    {lang}: {{\n")
    end = body.index("\n    },", start)
    block = body[start:end]
    keys: dict[str, str] = {}
    for line in block.splitlines()[1:]:
        for m in re.finditer(r'(?:^\s+|,\s*)([a-z0-9_]+):\s*("(?:[^"\\]|\\.)*")', line):
            keys[m.group(1)] = m.group(2)
    return keys


def strings(src: str):
    """(line number, text) of every string literal and template in JS source, comments skipped.

    A small scanner, enough for this code base: a / starts a regex where an expression may begin."""
    i, n, line = 0, len(src), 1
    prev = ""            # the last significant character, to tell a regex from a division
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c.isspace():
            i += 1
            continue
        if src.startswith("//", i):
            i = src.find("\n", i)
            i = n if i < 0 else i
            continue
        if src.startswith("/*", i):
            end = src.find("*/", i + 2)
            end = n if end < 0 else end + 2
            line += src.count("\n", i, end)
            i = end
            continue
        if c in "\"'`":
            j, start_line = i + 1, line
            while j < n and src[j] != c:
                if src[j] == "\\":
                    j += 1
                elif src[j] == "\n":
                    line += 1
                j += 1
            yield start_line, src[i + 1:j]
            i, prev = j + 1, c
            continue
        if c == "/" and (prev == "" or prev in "(,=:[!&|?{};+-*%<>~^"):
            j = i + 1
            in_class = False
            while j < n and src[j] != "\n":
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "[":
                    in_class = True
                elif src[j] == "]":
                    in_class = False
                elif src[j] == "/" and not in_class:
                    break
                j += 1
            i, prev = j + 1, "/"
            continue
        prev = c
        i += 1


def check() -> list[str]:
    problems: list[str] = []

    # 1. app.js's I18N and the literal keys the page uses
    app = read("app.js")
    span = table_span(app, "I18N")
    en, zh = lang_keys(app, "en", span), lang_keys(app, "zh", span)
    for k in sorted(set(en) - set(zh)):
        problems.append(f"app.js: I18N.zh has no {k}")
    for k in sorted(set(zh) - set(en)):
        problems.append(f"app.js: I18N.en has no {k}")
    for k, v in sorted(en.items()):
        if CJK.search(v):
            problems.append(f"app.js: I18N.en.{k} has Chinese: {v}")
    html = read("index.html")
    used = set(re.findall(r'\bt\("([a-z0-9_]+)"', app))
    used |= set(re.findall(r'data-i18n(?:-placeholder|-aria)?="([a-z0-9_]+)"', html))
    for k in sorted(used - set(en)):
        problems.append(f"t()/data-i18n key {k} is in neither I18N.en nor I18N.zh"
                        if k not in zh else f"t()/data-i18n key {k} is not in I18N.en")
    for k in sorted((used & set(en)) - set(zh)):
        problems.append(f"t()/data-i18n key {k} is not in I18N.zh")

    # 2. the other packages' TEXT tables
    for name in ("integrations.js", "status.js", "chiplights.js"):
        src = read(name)
        sp = table_span(src, "TEXT")
        t_en, t_zh = lang_keys(src, "en", sp), lang_keys(src, "zh", sp)
        if set(t_en) != set(t_zh):
            problems.append(f"{name}: TEXT.en and TEXT.zh keys differ: {sorted(set(t_en) ^ set(t_zh))}")
        for k, v in sorted(t_en.items()):
            if CJK.search(v):
                problems.append(f"{name}: TEXT.en.{k} has Chinese: {v}")

    # 3. Chinese written outside the tables
    for path in sorted(WEB.glob("*.js")):
        src = read(path.name)
        for table in TABLES.get(path.name, ()):
            a, b = table_span(src, table)
            src = src[:a] + "\n" * src.count("\n", a, b) + src[b:]       # keep the line numbers
        for ln, s in strings(src):
            bare = re.sub(r"\$\{[^}]*\}", "", s).strip()        # `＋ ${t("btn_add_camera")}` is the ＋ alone
            if CJK.search(bare) and bare not in ALLOWED:
                problems.append(f"{path.name}:{ln}: Chinese outside the I18N table: {s[:60]}")
    text = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group(0).count("\n"), html, flags=re.S)
    text = re.sub(r'<button type="button" class="chip" data-ex-lang="zh">[^<]*</button>', "", text)
    for ln, row in enumerate(text.splitlines(), 1):
        for frag in re.findall(r">([^<]*)<", row) + re.findall(r'="([^"]*)"', row):
            frag = frag.strip()
            if CJK.search(frag) and frag not in ALLOWED:
                problems.append(f"index.html:{ln}: Chinese text: {frag[:60]}")
    return problems


def main() -> int:
    problems = check()
    for p in problems:
        print(p)
    print(f"check_i18n: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
