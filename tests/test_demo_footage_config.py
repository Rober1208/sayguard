"""configs/demo_footage.yaml as it is committed: complete, the eight channels laptop 1 plays in the order and with the
names of the demo, consistent with the Mixkit list, and credited in both language versions of docs/VIDEO_SOURCES
(acceptance 1 and 3 of #44, the parts a test can check)."""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


cf = load("convert_footage", "scripts/convert_footage.py")
fv = load("fetch_videos_for_demo_footage", "scripts/fetch_videos.py")
CONFIG = cf.load_config(ROOT / "configs" / "demo_footage.yaml")
CLIPS = CONFIG["clips"]
DOCS = {"en": (ROOT / "docs" / "VIDEO_SOURCES.md").read_text(encoding="utf-8"),
        "zh-TW": (ROOT / "docs" / "VIDEO_SOURCES.zh-TW.md").read_text(encoding="utf-8")}
PACKAGE = {"en": DOCS["en"][DOCS["en"].index("## Demo footage package"):],          # the package's own section
           "zh-TW": DOCS["zh-TW"][DOCS["zh-TW"].index("## 展示素材包"):]}


def test_every_clip_has_a_source_a_licence_and_a_credit():
    for c in CLIPS:
        for key in ("source_url", "license", "license_url", "attribution"):
            assert c[key].strip(), (c["id"], key)
        assert c["source_url"].startswith("https://") and c["license_url"].startswith("https://")


def test_the_clips_are_laptop_1s_eight_channels_with_the_hard_hat_mode_names():
    """Laptop 1 gives channel N the Nth file of its streams folder in name order, and laptop 2 knows them by name.
    The demo now plays Warehouse_009 and the webcam instead (configs/demo.yaml, the captain, 12/2); this pack and
    hard-hat mode are kept."""
    assert [c["id"] for c in CLIPS] == [f"cam{n:02d}" for n in range(1, 9)]
    helmet = yaml.safe_load((ROOT / "configs" / "demo_helmet.yaml").read_text(encoding="utf-8"))["cameras"]
    for cam in helmet:
        mine = next(c for c in CLIPS if c["id"] == cam["id"])
        assert mine["camera"] == cam["name"] and cam["local_copy"].endswith(f"/videos/streams/{mine['id']}.mp4")


def test_the_clips_are_the_mixkit_clips_of_the_same_cameras():
    theirs = {c.cam: c for c in fv.CLIPS}
    for mine in CLIPS:
        clip = theirs[mine["id"]]
        assert mine["mode"] == "hardhat" and mine["use"] == "any"
        assert mine["source_url"] == clip.page and mine["title"] == clip.title
        assert mine["source"] == f"@work/videos/raw/{clip.file}"
        assert mine["license"] == fv.LICENSE and mine["license_url"] == fv.LICENSE_URL
        assert mine["start_s"] == clip.start_s


def test_one_format_for_every_camera_and_h265_for_one_or_two():
    assert CONFIG["formats"] == ["720p_h264"]
    h265 = [c["id"] for c in CLIPS if "720p_h265" in (c.get("extra_formats") or [])]
    assert 1 <= len(h265) <= 2


def test_no_retained_test_scene_is_in_the_package():
    for c in CLIPS:
        assert not any(scene in c["source"] for scene in cf.RETAINED_TEST_SCENES), c["id"]
        assert "face_check" not in c and "blur" not in c


@pytest.mark.parametrize("lang", sorted(DOCS))
def test_the_credits_page_has_every_clip(lang):
    doc = PACKAGE[lang]
    for c in CLIPS:
        for key in ("id", "camera", "license", "license_url"):
            assert c[key] in doc, (lang, c["id"], key)
        assert re.search(rf"\|\s*{re.escape(c['id'])}\s*\|\s*{re.escape(c['camera'])}\s*\|", doc), (lang, c["id"], "no table row")
    for url in {c["source_url"] for c in CLIPS}:
        assert url in doc, (lang, url)
    for credit in {c["attribution"] for c in CLIPS}:
        assert credit in doc, (lang, credit)


def test_both_language_versions_credit_the_same_clips():
    ids = {lang: set(re.findall(r"\|\s*(cam\d+)\s*\|", doc)) for lang, doc in PACKAGE.items()}
    assert ids["en"] == ids["zh-TW"] == {c["id"] for c in CLIPS}
    urls = {lang: set(re.findall(r"<(https://[^>]+)>", doc)) for lang, doc in PACKAGE.items()}
    assert urls["en"] == urls["zh-TW"]
