"""B16 (#53): no chip numbers on screen where a model runs on the UGen300 (AGENTS.md section 8, item 9).

config.hide_chip_numbers decides (dashboard.chip_numbers: auto | hide | show); /api/config hands it to the dashboard,
the pipeline leaves the frame rate out of the tiles, and the status page leaves out the load estimate."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml
from fastapi.testclient import TestClient

from sayguard import annotate, cameras, site_view, status
from sayguard.config import hide_chip_numbers
from sayguard.runtime import current
from tests.test_cameras import env, make_app, write_config  # noqa: F401  (env: fixture)
from tests.test_status import pipe, st

ROOT = Path(__file__).resolve().parents[1]


def _cfg(name: str) -> dict:
    return yaml.safe_load((ROOT / "configs" / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name, hidden", [
    ("product.yaml", True),          # the installed product: everything on the chip
    ("demo_helmet.yaml", True),
    ("demo_warehouse.yaml", True),
    ("site.yaml", False),            # Stage I on a PC: the estimates stay
    ("warehouse.yaml", False),
    ("dev_local.yaml", False),
])
def test_the_shipped_configs(name, hidden):
    assert hide_chip_numbers(_cfg(name)) is hidden


@pytest.mark.parametrize("block, hidden", [
    ({"detector": {"backend": "hailo"}}, True),
    ({"llm": {"backend": "hailo"}}, True),
    ({"asr": {"backend": "hailo"}}, True),
    ({"verifier": {"enabled": True, "backend": "clip_hailo"}}, True),
    ({"detector": {"backend": "ultralytics"}, "llm": {"base_url": "http://127.0.0.1:11434"}}, False),
    ({}, False),
])
def test_auto_hides_them_when_any_model_runs_on_the_chip(block, hidden):
    assert hide_chip_numbers(block) is hidden
    assert hide_chip_numbers({**block, "dashboard": {"chip_numbers": "auto"}}) is hidden
    assert hide_chip_numbers({**block, "dashboard": {"chip_numbers": "something else"}}) is hidden
    assert hide_chip_numbers({**block, "dashboard": "not a mapping"}) is hidden


def test_hide_and_show_say_it_outright():
    on_chip = {"detector": {"backend": "hailo"}}
    assert hide_chip_numbers({"dashboard": {"chip_numbers": "hide"}}) is True
    assert hide_chip_numbers({**on_chip, "dashboard": {"chip_numbers": "show"}}) is False
    assert hide_chip_numbers({**on_chip, "dashboard": {"chip_numbers": " Show "}}) is False


@pytest.mark.parametrize("overrides, hidden", [
    (None, False),
    ({"detector.backend": "hailo"}, True),      # serve --backend hailo: the same config on the chip hides them
])
def test_api_config_says_whether_to_hide_them(env, overrides, hidden):
    app, _ = make_app(write_config(env), overrides=overrides)
    try:
        c = TestClient(app, client=("127.0.0.1", 50000))       # a read: no login needed at the PC
        assert c.get("/api/config").json()["hide_chip_numbers"] is hidden
    finally:
        cameras.stop_current(app, wait_s=1)


def _title_bar(img: np.ndarray) -> np.ndarray:
    """The right end of the tile's title bar, where the frame rate is drawn."""
    return img[:24, -80:]


def test_a_tile_without_a_frame_rate_has_none_drawn():
    frame = np.full((360, 640, 3), 90, np.uint8)
    with_fps = annotate.draw(frame, "cam01 Gate", [], [], {}, {}, [], 9.8, blur=False)
    without = annotate.draw(frame, "cam01 Gate", [], [], {}, {}, [], None, blur=False)
    assert (_title_bar(with_fps) != _title_bar(without)).any()          # the "9.8 fps" text is gone
    assert len(np.unique(_title_bar(without).reshape(-1, 3), axis=0)) == 1   # only the bar's own colour is left
    site_with = site_view.draw_site_tile(frame, "Camera 00", [], [], {}, {}, 9.8, blur=False)
    site_without = site_view.draw_site_tile(frame, "Camera 00", [], [], {}, {}, None, blur=False)
    assert (_title_bar(site_with) != _title_bar(site_without)).any()
    assert len(np.unique(_title_bar(site_without).reshape(-1, 3), axis=0)) == 1


@pytest.mark.parametrize("overrides, drawn", [(None, True), ({"detector.backend": "hailo"}, False)])
def test_the_pipeline_leaves_the_frame_rate_out_of_the_tiles_on_the_chip(env, overrides, drawn):
    app, _ = make_app(write_config(env), overrides=overrides)
    try:
        assert current(app).pipe.tile_fps is drawn
    finally:
        cameras.stop_current(app, wait_s=1)


@pytest.mark.parametrize("lang, word", [("zh", "加速運作中"), ("en", "accelerating")])
def test_the_status_page_leaves_out_the_load_when_they_are_hidden(lang, word):
    s = st(chip={"code": "ok", "owner": "self", "users": ["detector"], "active": [], "generating": False},
           hailo={"load_batch8_pct": 41.2})
    shown = status.build_plain_status(pipe(), s, lang)["chip_summary"]
    assert word in shown and "41%" in shown
    p = pipe()
    p.cfg = {"detector": {"backend": "hailo"}}
    hidden = status.build_plain_status(p, s, lang)["chip_summary"]
    assert word in hidden and "%" not in hidden and "41" not in hidden
    p.cfg = {"detector": {"backend": "hailo"}, "dashboard": {"chip_numbers": "show"}}
    assert "41%" in status.build_plain_status(p, s, lang)["chip_summary"]


def test_a_pipeline_without_cfg_still_gets_a_status():
    s = st(chip={"code": "ok", "owner": "self", "users": ["detector"], "active": [], "generating": False},
           hailo={"load_batch8_pct": 41.2})
    p = SimpleNamespace(detector=SimpleNamespace(name="YOLOv8s (HailoRT)"), _ov_enabled=False)
    assert "41%" in status.build_plain_status(p, s, "en")["chip_summary"]
