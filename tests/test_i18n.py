"""B13 (#40): the dashboard in one language at a time (scripts/check_i18n.py), the wizard's example rules,
and the shared helpers other packages' scripts use (docs/INTERFACES.md section 12)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_i18n  # noqa: E402

APP = (ROOT / "web" / "app.js").read_text(encoding="utf-8").replace("\r\n", "\n")
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")
CSS = (ROOT / "web" / "style.css").read_text(encoding="utf-8").replace("\r\n", "\n")


def test_the_dashboard_has_no_chinese_outside_its_tables_and_no_missing_key():
    assert check_i18n.check() == []
    assert check_i18n.main() == 0


def with_app(monkeypatch, app: str) -> list[str]:
    real = check_i18n.read
    monkeypatch.setattr(check_i18n, "read", lambda name: app if name == "app.js" else real(name))
    return check_i18n.check()


@pytest.mark.parametrize("change, found", [
    # a Chinese toast written in place, not through t()
    (lambda a: a.replace("function setLang(next) {", 'function setLang(next) {\n    toast("已切換");', 1),
     "Chinese outside the I18N table: 已切換"),
    # also in a template and after a regex literal with a quote in it
    (lambda a: a.replace("function setLang(next) {", 'function setLang(next) {\n    /"/.test(x);\n    const z = `第 ${n} 台`;', 1),
     "Chinese outside the I18N table: 第 ${n} 台"),
    # a key the page uses that no table has
    (lambda a: a.replace("function setLang(next) {", 'function setLang(next) {\n    t("no_such_key_b13");', 1),
     "no_such_key_b13 is in neither"),
    # a key only English has
    (lambda a: a.replace('\n    zh: {\n', '\n    zh: {\n', 1).replace('      examples: "試試範例",\n', "", 1),
     "I18N.zh has no examples"),
    # Chinese inside the English table
    (lambda a: a.replace('examples: "Try an example"', 'examples: "Try an example 範例"', 1),
     "I18N.en.examples has Chinese"),
])
def test_the_check_finds_what_it_is_for(monkeypatch, change, found):
    app = change(APP)
    assert app != APP
    problems = with_app(monkeypatch, app)
    assert any(found in p for p in problems), problems


def test_the_wizard_shows_only_the_page_language_examples():
    chips = re.findall(r'<button type="button" class="chip"([^>]*)>([^<]*)</button>', HTML)
    assert len(chips) == 4
    for attrs, text in chips:
        lang = "zh" if check_i18n.CJK.search(text) else "en"
        assert f'data-ex-lang="{lang}"' in attrs, text
    # the chips a configuration brings get the same mark (applyConfig)
    assert 'chips.querySelectorAll(".chip").forEach((b) => { b.dataset.exLang = exampleLang(b.textContent); });' in APP
    rule = CSS[CSS.index("/* B13: the wizard shows only"):]
    rule = rule[:rule.index("{ display: none; }")]
    for sel in ('html[lang="en"] .wiz-say .chip[data-ex-lang="zh"]',
                'html[lang^="zh"] .wiz-say .chip[data-ex-lang="en"]',
                'html[lang="en"] .wiz-say .examples:not(:has(.chip[data-ex-lang="en"]))',
                'html[lang^="zh"] .wiz-say .examples:not(:has(.chip[data-ex-lang="zh"]))'):
        assert sel in rule
    # applyStatic sets the attribute the rule reads
    assert 'document.documentElement.lang = lang === "zh" ? "zh-Hant-TW" : "en";' in APP


def test_other_scripts_get_the_language_and_the_state_from_app_js():
    exported = APP[APP.index("window.SayGuard = Object.assign("):]
    exported = exported[:exported.index("});")]
    for name in ("api,", "lang: () => lang,", "onLang(fn)", "onState(fn)"):
        assert name in exported
    set_lang = APP[APP.index("function setLang(next) {"):APP.index("\n  }\n", APP.index("function setLang(next) {"))]
    assert "tell(langFns, lang);" in set_lang
    poll = APP[APP.index("async function pollState() {"):APP.index("\n  }\n", APP.index("async function pollState() {"))]
    assert poll.index("renderState();") < poll.index("tell(stateFns, st);")
