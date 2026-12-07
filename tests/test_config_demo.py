"""B16 (#53): configs/demo*.yaml, the 12/19 demo settings for laptop 2 (docs/DEMO_CHECKLIST.md).

They must run with no internet and no PyTorch (laptop 2 has neither), keep their own state folders, hide the chip's
numbers, and use the development scene Warehouse_009, never the held-out Warehouse_010.  configs/demo.yaml is the one
setting of the demo (the captain, 12/2): laptop 1's 13 cameras in camsim's order, the hard-hat rule on the webcam
only.  The two older modes stay tested: hard-hat mode reads laptop 1's cameras with a local copy each, warehouse mode
plays Warehouse_009 on its floor plan."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from sayguard import shifts
from sayguard.cameras import check_camera_list
from sayguard.config import hide_chip_numbers, load_config
from sayguard.rules import Rule
from sayguard.rules import parser as rule_parser
from sayguard.server import dashboard_cameras

ROOT = Path(__file__).resolve().parents[1]
DEMOS = ["demo.yaml", "demo_helmet.yaml", "demo_warehouse.yaml"]
# The Site line of configs/demo.yaml: the captain's long form (12/2, #138 comment 7337026085), or the short form the
# captain approved for screens that cut the long one off (12/2, #53 comment 7345852307).  Both say the warehouse
# videos are synthetic, where they come from, and that Hardhat is live.
SITE_LINES = (
    "All warehouse videos: NVIDIA PhysicalAI-SmartSpaces open dataset (synthetic, CC BY 4.0) \u00b7 Hardhat: live webcam",
    "Synthetic warehouse videos: NVIDIA, CC BY 4.0 \u00b7 Hardhat: live webcam",
)


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    return tmp_path


def _raw(name: str) -> dict:
    return yaml.safe_load((ROOT / "configs" / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", DEMOS)
def test_a_demo_config_loads_and_keeps_its_own_state_folder(work, name):
    cfg = load_config(ROOT / "configs" / name)
    check_camera_list(cfg)
    folder = f"@work/state-{name[:-len('.yaml')]}/"       # docs/INTERFACES.md section 2: one state folder per config
    assert cfg["local_file"] == folder + "local.yaml"
    for key in ("rules_file", "events_db", "snapshots_dir"):
        assert cfg[key].startswith(folder), key
    for r in cfg["default_rules"]:
        Rule(**r)


@pytest.mark.parametrize("name", DEMOS)
def test_a_demo_config_needs_no_pytorch_and_no_internet(name):
    """Laptop 2 has no PyTorch (D4) and no internet: every model is a HEF on the chip, open vocabulary is off."""
    cfg = _raw(name)
    assert cfg["detector"]["backend"] == "hailo" and cfg["detector"]["hef"].endswith(".hef")
    assert cfg["open_vocab"]["enabled"] is False
    assert cfg["llm"]["backend"] == "hailo" and "base_url" not in cfg["llm"]
    a = cfg["asr"]
    assert a["backend"] == "hailo_sensevoice" or (a["backend"] == "hailo" and a["hef"].endswith(".hef"))
    v = cfg["verifier"]
    assert v["enabled"] is False or v["backend"] == "clip_hailo"
    assert ".pt\"" not in (ROOT / "configs" / name).read_text(encoding="utf-8")      # no PyTorch weights anywhere


@pytest.mark.parametrize("name", DEMOS)
def test_a_demo_config_hides_the_chip_numbers(name):
    cfg = _raw(name)
    assert cfg["dashboard"]["chip_numbers"] == "hide" and hide_chip_numbers(cfg) is True


def test_hard_hat_mode_reads_laptop_1_with_a_local_copy_for_each_camera(work):
    cfg = load_config(ROOT / "configs" / "demo_helmet.yaml")
    cams = cfg["cameras"]
    assert [c["channel"] for c in cams] == [1, 2, 3, 4]          # channel 5 is left for the wizard example
    for n, c in enumerate(cams, start=1):
        assert c["source"] == f"rtsp://192.0.2.1:8554/Streaming/Channels/{n}02"   # docs/DEMO_LAPTOPS.md
        assert c["local_copy"] == f"@work/videos/streams/cam{n:02d}.mp4"           # laptop 1's Nth file
    assert all(c.get("has_local_copy") is True for c in dashboard_cameras(cfg))
    assert all("local_copy" not in c for c in dashboard_cameras(cfg))              # never the path


@pytest.mark.parametrize("name", ["demo.yaml", "demo_helmet.yaml"])
def test_laptop_1_camera_names_are_not_shift_words(name):
    """docs/DEMO_CHECKLIST.md: a camera called A, Day or Night would swallow spoken shifts (B12)."""
    for c in _raw(name)["cameras"]:
        assert c["name"].lower() not in ("a", "day", "night") and " " not in c["name"]   # one word: camsim --names


def _parsed_examples(name: str) -> list:
    cfg = load_config(ROOT / "configs" / name)
    assert cfg["examples"]
    rules = []
    for text in cfg["examples"]:
        res = rule_parser.parse(text, dashboard_cameras(cfg), cfg["zones"], None, supported_objects=None,
                                shifts=shifts.default_shifts())
        assert res.rule is not None and not res.problems, (text, res.problems)
        assert res.rule.time_window is None, text                  # works in a daytime show
        rules.append((text, res.rule))
    return rules


@pytest.mark.parametrize("name", ["demo.yaml", "demo_helmet.yaml"])
def test_the_examples_parse_into_all_day_rules_without_problems(work, name):
    _parsed_examples(name)


def test_the_demo_reads_laptop_1s_13_channels_then_three_files_of_its_own(work):
    """16 cameras (the captain, 12/2).  Laptop 1 (tools/camsim/camsim.env.cmd): --channels 13 --names W09-01,...,W09-12,
    Hardhat --input <the 12 videos of Warehouse_009> --input webcam, so channel N is camNN.  cam14-cam16 play cameras 0,
    5 and 10 of Warehouse_010 from laptop 2's own disk.  No local copy anywhere."""
    cfg = load_config(ROOT / "configs" / "demo.yaml")
    cams = cfg["cameras"]
    assert [c["id"] for c in cams] == [f"cam{n:02d}" for n in range(1, 17)]
    assert [c["name"] for c in cams] == ([f"W09-{n:02d}" for n in range(1, 13)] + ["Hardhat"]
                                         + [f"W10-{n:02d}" for n in range(1, 4)])
    assert [c["zone"] for c in cams] == ["warehouse"] * 12 + ["workshop"] + ["warehouse"] * 3
    for n, c in enumerate(cams[:13], start=1):
        assert c["channel"] == n
        assert c["source"] == f"rtsp://192.0.2.1:8554/Streaming/Channels/{n}02"   # docs/DEMO_LAPTOPS.md
    raw = _raw("demo.yaml")["cameras"]
    assert [c["source"] for c in raw[13:]] == [f"@work/videos/site/Warehouse_010/Camera_{n:04d}.mp4" for n in (0, 5, 10)]
    assert all("channel" not in c and "ip" not in c for c in raw[13:])           # files, not laptop 1
    assert all("local_copy" not in c for c in raw)
    assert not any(c.get("has_local_copy") for c in dashboard_cameras(cfg))


def test_the_demo_has_the_hard_hat_rule_on_the_webcam_only(work):
    """#138: only Hardhat gets the hard-hat rule; the 15 warehouse cameras get none."""
    cfg = load_config(ROOT / "configs" / "demo.yaml")
    hardhat = [c["id"] for c in cfg["cameras"] if c["name"] == "Hardhat"]
    rules = [Rule(**r) for r in cfg["default_rules"]]
    assert len(rules) == 1 and rules[0].type == "no_helmet"
    assert rules[0].cameras == hardhat == ["cam13"] and not rules[0].zones


def test_the_demo_examples_cover_the_warehouse_and_the_workshop_in_both_languages(work):
    seen = {(r.zones[0], text.isascii()) for text, r in _parsed_examples("demo.yaml") if len(r.zones) == 1}
    assert seen == {(z, en) for z in ("warehouse", "workshop") for en in (True, False)}


def test_the_demo_speaks_through_sensevoice_on_the_chip():
    """#164: laptop 2 runs SenseVoice-Small since 12/5, so Chinese comes out without Whisper-Small's "?"."""
    from sayguard import asr
    a = _raw("demo.yaml")["asr"]
    assert a["backend"] == "hailo_sensevoice" and a["backend"] in asr.BACKENDS


def test_the_demo_names_its_footage_and_plays_the_held_out_scene_only_from_its_own_disk():
    """The Site line says where every warehouse video comes from (the captain, 12/2).  Warehouse_010 is a held-out test
    scene: only its three files on laptop 2, nothing else of it (no calibration, no zones, nothing tuned on it)."""
    cfg = _raw("demo.yaml")
    assert cfg["site_name"] in SITE_LINES                      # the long form, or the approved short one (12/2)
    for part in ("ynthetic", "NVIDIA", "CC BY 4.0", "Hardhat: live webcam"):
        assert part in cfg["site_name"], part
    held_out = [c for c in cfg["cameras"] if "Warehouse_010" in str(c)]
    assert [c["id"] for c in held_out] == ["cam14", "cam15", "cam16"]
    text = (ROOT / "configs" / "demo.yaml").read_text(encoding="utf-8")
    uses = [ln for ln in text.splitlines() if "Warehouse_010/" in ln and not ln.lstrip().startswith("#")]
    assert len(uses) == 3                                       # the three camera lines, nothing else
    assert "site" not in cfg                                  # no floor plan (the captain, 12/2)


def test_warehouse_mode_uses_the_development_scene_and_a6s_hef():
    cfg = _raw("demo_warehouse.yaml")
    text = (ROOT / "configs" / "demo_warehouse.yaml").read_text(encoding="utf-8")
    assert cfg["detector"]["hef"] == "@work/models/site_yolov8s_r544.hef"       # A6 (#21)
    assert "Warehouse_009" in cfg["site"]["calibration"] and "Warehouse_009" in cfg["site"]["plan"]
    assert all("Warehouse_009" in c["source"] for c in cfg["cameras"])
    assert "Warehouse_010/" not in text                        # the held-out test scene (lead, #53)
    eval_cfg = _raw("eval/warehouse_009.yaml")
    assert cfg["zones"] == eval_cfg["zones"] and cfg["cameras"] == eval_cfg["cameras"]
