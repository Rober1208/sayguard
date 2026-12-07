"""tools/ugen_monitor, the compute monitor shown next to SayGuard: the numbers measured on the chip stay out of the
public view (AGENTS.md section 8 item 9), and the page is built on any laptop CPU. workloads.py needs only the standard
library; monitor.py and probe_win.py read Windows counters and are checked by hand on laptop 2."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STATE = {"stats": {"frames_per_s": 12.3, "det_batch_ms": 456.0, "batch_size": 8.0},       # made-up values, not measured
         "hailo": {"load_batch8_pct": 7.0},
         "cameras": {"cam01": {"online": True, "fps": 1.1}, "cam02": {"online": True, "fps": 2.2}}}
INTEL = {"cpu": "Intel(R) Core(TM) i5-10500H CPU @ 2.50GHz", "base_mhz": 2500, "cores": 6, "logical": 12}
AMD = {"cpu": "AMD Ryzen 7 5800H with Radeon Graphics", "base_mhz": 3200, "cores": 8, "logical": 16}


@pytest.fixture(scope="module")
def workloads():
    spec = importlib.util.spec_from_file_location("ugen_monitor_workloads", ROOT / "tools" / "ugen_monitor" / "workloads.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rows(workloads, machine, internal):
    snap = {"machine": dict(machine)}
    workloads.build(snap, STATE, {}, workloads.model_files(cfg={}), workloads.ActivityTracker(), internal=internal)
    return snap, {r["key"]: r for r in snap.get("workloads", [])}


def test_the_public_view_carries_no_number_measured_on_the_chip(workloads):
    snap, by_key = rows(workloads, INTEL, internal=False)
    assert by_key, "no workload rows"
    assert not [k for k, r in by_key.items() if "internal" in r]
    text = repr(snap)
    assert "frames/s" not in text and "456 ms" not in text and "7% of Hailo" not in text


def test_the_internal_view_shows_them(workloads):
    _, by_key = rows(workloads, INTEL, internal=True)
    assert "measured 12.3 frames/s" in by_key["detect"]["internal"]
    assert "batch 456 ms" in by_key["detect"]["internal"]


@pytest.fixture(scope="module")
def monitor():
    spec = importlib.util.spec_from_file_location("ugen_monitor_main", ROOT / "tools" / "ugen_monitor" / "monitor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("chip", [{"chip_busy": {"5s": {"any": 0.5}}},
                                  {"chip_perf": {"state": "ok", "fresh": True, "nnc_pct": 10}},
                                  {"chip_shown": True}], ids=["busy", "chip_perf_only", "shown"])
def test_a_recording_with_chip_numbers_replays_only_with_show_chip(monitor, tmp_path, chip):
    rec = tmp_path / "rec.jsonl"
    rec.write_text(json.dumps({"v": 1, "t": 0, "live": True, "mode": "public", **chip}) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="--show-chip"):
        monitor.Replayer(rec)
    assert monitor.Replayer(rec, show_chip=True).frames


@pytest.mark.parametrize("machine", [AMD, {}], ids=["amd", "unknown"])
def test_a_cpu_without_a_known_fp32_peak_still_gets_a_page(workloads, machine):
    _, by_key = rows(workloads, machine, internal=False)       # no FP32 peak: the comparison is left out, no crash
    assert "detect" in by_key
