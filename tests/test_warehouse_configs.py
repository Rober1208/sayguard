"""configs/warehouse.yaml and configs/eval/warehouse_009.yaml: the shipped site detector and what must stay as it was."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = [ROOT / "configs" / "warehouse.yaml", ROOT / "configs" / "eval" / "warehouse_009.yaml"]


@pytest.mark.parametrize("path", CONFIGS, ids=lambda p: p.name)
def test_the_warehouse_configs_ship_the_544x960_hef(path):
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert cfg["detector"]["hef"] == "@work/models/site_yolov8s_r544.hef"


def _detector_comments(path):
    """Every comment inside the `detector:` block (the hef line and the lines around it)."""
    out, inside = [], False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("detector:"):
            inside = True
            continue
        if inside and line and not line[0].isspace() and not line.startswith("#"):
            break
        if inside and "#" in line:
            out.append(line.split("#", 1)[1])
    return out


@pytest.mark.parametrize("path", CONFIGS, ids=lambda p: p.name)
def test_no_measured_chip_number_in_the_detector_comments(path):
    """AGENTS.md section 8, rule 9: numbers measured on the chip stay out of the repo. The 10 FPS in the comment is the
    spec, not a measurement; a load percentage (derived from a measurement) must not be there. Every number must be a
    spec or HEF-shape figure, on any line of the detector block."""
    comments = _detector_comments(path)
    assert comments
    allowed = {"10", "12", "15", "544", "960", "4", "640"}   # 640: the dashboard estimate's reference size
    for comment in comments:
        assert "%" not in comment, comment
        assert "enough" not in comment.lower() and "足夠" not in comment   # lead's review: 15 FPS is "no margin"
        assert set(re.findall(r"\d+(?:\.\d+)?", comment.replace("UGen300", ""))) <= allowed, comment


def test_the_dev_scene_evaluation_keeps_the_detector_settings_its_frozen_results_were_measured_with():
    """The dev scene is not tuned: conf, imgsz and half stay as they were when docs/results/site_eval_warehouse_009.json
    was measured."""
    det = yaml.safe_load(CONFIGS[1].read_text(encoding="utf-8"))["detector"]
    assert (det["conf"], det["imgsz"], det["half"]) == (0.25, 960, True)


def test_the_dev_scene_evaluation_keeps_the_rules_its_frozen_results_were_measured_with():
    """docs/results/site_eval_warehouse_009.json was measured with no default_rules (so --all-zones adds a zone check
    for every zone); adding rules here would make a rerun differ from the frozen result."""
    cfg = yaml.safe_load(CONFIGS[1].read_text(encoding="utf-8"))
    assert cfg["default_rules"] == []
