"""B18 (#153): tools/demo/count_people.py, which picks N for "more than N people are in the warehouse" from the
Warehouse_009 tiles only (cam01-cam12); Warehouse_010 (cam14-cam16) is held out and never read into a result."""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "demo"))
import count_people as cp  # noqa: E402


def _state(people: dict[str, int], offline: tuple[str, ...] = ()) -> dict:
    cams = {f"cam{n:02d}": {"online": True, "people": 0, "fps": 10.0} for n in range(1, 17)}
    for cid, v in people.items():
        cams[cid]["people"] = v
    for cid in offline:
        cams[cid]["online"] = False
    return {"cameras": cams}


def _rows(per_second: list[dict[str, int]]) -> list:
    return [(float(i), cp.read_tiles(_state(p))[0]) for i, p in enumerate(per_second)]


def test_only_the_warehouse_009_cameras_are_read():
    counts, fps = cp.read_tiles(_state({"cam01": 3, "cam14": 9, "cam16": 7}))
    assert list(counts) == list(cp.W009) == [f"cam{n:02d}" for n in range(1, 13)]
    assert not set(counts) & set(cp.HELD_OUT) and not set(fps) & set(cp.HELD_OUT)
    assert counts["cam01"] == 3 and fps["cam01"] == 10.0


def test_the_kept_cameras_are_the_demo_configs_warehouse_009_ones():
    """configs/demo.yaml (PR #150) may not be merged yet: then only the ids are checked."""
    cfg = ROOT / "configs" / "demo.yaml"
    if not cfg.exists():
        assert cp.HELD_OUT == ("cam14", "cam15", "cam16")
        return
    cams = yaml.safe_load(cfg.read_text(encoding="utf-8"))["cameras"]
    w009 = [c["id"] for c in cams if c.get("channel") in range(1, 13)]
    w010 = [c["id"] for c in cams if "Warehouse_010" in str(c.get("source", ""))]
    assert w009 == list(cp.W009) and w010 == list(cp.HELD_OUT)


def test_an_offline_camera_is_blank_and_breaks_a_run():
    counts, _ = cp.read_tiles(_state({"cam02": 5}, offline=("cam02",)))
    assert counts["cam02"] is None
    rows = [(0.0, {**{c: 0 for c in cp.W009}, "cam02": 5}),
            (1.0, {**{c: 0 for c in cp.W009}, "cam02": None}),
            (2.0, {**{c: 0 for c in cp.W009}, "cam02": 5})]
    assert cp.lit_tiles(rows, n=2, hold=2) == [0, 0, 0]


def test_a_tile_lights_only_after_hold_seconds_above_n():
    rows = _rows([{"cam01": 4}, {"cam01": 4}, {"cam01": 4}, {"cam01": 1}])
    assert cp.lit_tiles(rows, n=3, hold=2) == [0, 1, 1, 0]
    assert cp.lit_tiles(rows, n=3, hold=1) == [1, 1, 1, 0]
    assert cp.lit_tiles(rows, n=4, hold=1) == [0, 0, 0, 0]          # "more than N": 4 is not more than 4


def test_the_table_and_the_suggested_range():
    # cam01-cam04 have 5 people, cam05-cam08 have 3, the rest 1: for N = 1 or 2 eight tiles light, for N = 3 or 4
    # four do, for N = 5 none.  So 2-6 tiles light all the time for N = 3-4 only.
    second = {**{f"cam{n:02d}": 5 for n in range(1, 5)}, **{f"cam{n:02d}": 3 for n in range(5, 9)},
              **{f"cam{n:02d}": 1 for n in range(9, 13)}}
    rows = _rows([second] * 10)
    lines = cp.table(rows, hold=2)
    share = {ln["n"]: ln["share"] for ln in lines}
    assert [ln["n"] for ln in lines] == [0, 1, 2, 3, 4, 5]
    assert share[3] == share[4] == 0.9                               # the first second never lights (hold 2)
    assert share[0] == share[1] == share[2] == share[5] == 0.0
    assert cp.suggest(lines, most=0.5) == (3, 4)
    assert cp.suggest(lines, most=0.95) is None
    text = cp.render(rows, lines, hold=2, most=0.5)
    assert "Suggested N (share at least 50%): 3-4" in text and "cam14" in text   # it says W010 was not used


def test_by_default_a_tile_is_lit_whenever_its_count_is_above_n():
    """The count rule's red bar is drawn on every frame above N, at once; its 2 s only delays the alert event."""
    rows = _rows([{"cam01": 4, "cam02": 4}, {"cam01": 3, "cam02": 4}] * 3)
    lines = cp.table(rows)
    assert cp.lit_tiles(rows, n=3, hold=1) == [2, 1] * 3
    assert next(ln for ln in lines if ln["n"] == 3)["share"] == 0.5     # 2 tiles in half of the seconds
    assert "the red bar shows at once" in cp.render(rows, lines, hold=1, most=0.5)


def test_a_held_out_camera_never_changes_the_result():
    base = {f"cam{n:02d}": 3 for n in range(1, 13)}
    a = _rows([base] * 5)
    b = [(float(i), cp.read_tiles(_state({**base, "cam14": 50, "cam15": 50, "cam16": 50}))[0]) for i in range(5)]
    assert cp.table(a) == cp.table(b)


def test_a_run_samples_once_a_second_and_survives_a_failed_read(tmp_path):
    now = [0.0]
    states = [_state({"cam01": 2}), RuntimeError("busy"), _state({"cam01": 3})]

    def fetch():
        s = states.pop(0)
        if isinstance(s, Exception):
            raise s
        return s

    def sleep(dt):
        now[0] += dt

    said = []
    rows, fps_rows = cp.collect(3, fetch, clock=lambda: now[0], sleep=sleep, wall=lambda: now[0], say=said.append)
    assert [r[1]["cam01"] for r in rows] == [2, None, 3]
    assert [t for t, _ in rows] == [0.0, 1.0, 2.0]
    assert any("read failed" in s for s in said)
    cp.write_csv(tmp_path / "samples.csv", rows)
    assert cp.read_samples(tmp_path / "samples.csv") == rows


def test_the_command_writes_its_files_outside_the_repository(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cp, "fetch_state", lambda url: _state({"cam01": 4, "cam02": 4, "cam03": 4}))
    monkeypatch.setattr(cp.time, "sleep", lambda dt: None)
    assert cp.main(["--seconds", "3", "--out", str(tmp_path / "run")]) == 0
    files = sorted(p.name for p in (tmp_path / "run").iterdir())
    assert files == ["fps.csv", "samples.csv", "table.md"]
    head = (tmp_path / "run" / "samples.csv").read_text(encoding="utf-8").splitlines()[0]
    assert head == "time," + ",".join(cp.W009)
    assert cp.main(["--from", str(tmp_path / "run" / "samples.csv")]) == 0
    assert "Suggested N" in capsys.readouterr().out
