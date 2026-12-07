"""How many people each Warehouse_009 tile counts, to choose N for the 12/19 demo's spoken rule (B18, #153).

The stage says "Warn me if more than N people are in the warehouse" and a judge calls out N.  This tool measures,
on laptop 2 while the demo runs (configs/demo.yaml, laptop 1 streaming), which N lights 2-6 tiles most of the time.
It needs nothing but Python's standard library:

    python count_people.py                          # 300 s: one 5-minute loop of the Warehouse_009 videos
    python count_people.py --seconds 60             # a shorter look
    python count_people.py --from <run folder>\\samples.csv     # the table again, from a saved run

It reads http://127.0.0.1:8000/api/state once a second (a read on laptop 2 itself needs no PIN) and keeps only cam01-
cam12, the twelve Warehouse_009 streams.  cam14-cam16 play Warehouse_010, a held-out test scene: N is never chosen on
them (the captain, 12/2), so they are not read into any file, and no option brings them in.

A tile is lit at a sample when its count is above N: the count rule's red bar is drawn on every frame whose count is
above N, at once (its min_duration_s, 2 s at medium sensitivity, only delays the alert event and the tile's flash).
/api/state's "people" is that same per-frame count.  --hold 2 instead asks for two samples in a row, the event's
view.  For each N the table gives the share of seconds in which 2-6 tiles are lit; the suggested range is every N
whose share is at least --most (half).

The files go to a new folder under <home>\\b18_counts\\ (never into the repository):
    samples.csv   the time, then the people count of each Warehouse_009 camera (blank while offline)
    table.md      the N table and the suggested range, for #153
    fps.csv       each Warehouse_009 camera's frame rate, per second: for the issue only, never the repository
                  (the chip's numbers stay out of repo files, AGENTS.md section 8, item 9)
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable

W009 = tuple(f"cam{n:02d}" for n in range(1, 13))   # configs/demo.yaml: W09-01 ... W09-12, laptop 1's channels 1-12
HELD_OUT = ("cam14", "cam15", "cam16")              # W10-01 ... W10-03: Warehouse_010, never used to choose N
DEFAULT_URL = "http://127.0.0.1:8000/api/state"
LIT_RANGE = (2, 6)                                  # "most of the time 2-6 tiles light" (#153)

Row = tuple[float, dict[str, int | None]]


def fetch_state(url: str = DEFAULT_URL, timeout: float = 3.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def read_tiles(state: dict) -> tuple[dict[str, int | None], dict[str, float | None]]:
    """The people count and frame rate of each Warehouse_009 camera; None for one that is offline or missing.
    Nothing else of the state is kept, so the held-out cameras never reach a file."""
    cams = state.get("cameras") or {}
    counts: dict[str, int | None] = {}
    fps: dict[str, float | None] = {}
    for cid in W009:
        c = cams.get(cid)
        if not isinstance(c, dict) or not c.get("online"):
            counts[cid], fps[cid] = None, None
            continue
        counts[cid] = int(c.get("people") or 0)
        fps[cid] = float(c.get("fps") or 0.0)
    return counts, fps


def lit_tiles(rows: list[Row], n: int, hold: int) -> list[int]:
    """For each second, how many tiles have had more than n people for the last `hold` samples in a row.  An offline
    sample (None) breaks the run."""
    run = {cid: 0 for cid in W009}
    out = []
    for _, counts in rows:
        lit = 0
        for cid in W009:
            v = counts.get(cid)
            run[cid] = run[cid] + 1 if v is not None and v > n else 0
            lit += run[cid] >= hold
        out.append(lit)
    return out


def table(rows: list[Row], hold: int = 1, lo: int = LIT_RANGE[0], hi: int = LIT_RANGE[1]) -> list[dict]:
    """One line per N from 0 to the largest count seen: the share of seconds with lo-hi lit tiles, and the fewest,
    usual (median) and most tiles lit."""
    top = max((v for _, c in rows for v in c.values() if v is not None), default=0)
    lines = []
    for n in range(0, max(top, 1) + 1):
        lit = lit_tiles(rows, n, hold)
        share = sum(lo <= k <= hi for k in lit) / len(lit) if lit else 0.0
        srt = sorted(lit)
        lines.append({"n": n, "share": share, "min": srt[0] if srt else 0,
                      "median": srt[len(srt) // 2] if srt else 0, "max": srt[-1] if srt else 0,
                      "none_lit": sum(k == 0 for k in lit) / len(lit) if lit else 0.0})
    return lines


def suggest(lines: list[dict], most: float = 0.5) -> tuple[int, int] | None:
    """The smallest and largest N whose share is at least `most`; None when no N reaches it."""
    ok = [ln["n"] for ln in lines if ln["share"] >= most]
    return (min(ok), max(ok)) if ok else None


def render(rows: list[Row], lines: list[dict], hold: int, most: float) -> str:
    online = [sum(v is not None for v in c.values()) for _, c in rows]
    rng = suggest(lines, most)
    out = [f"Warehouse_009 people per tile (cam01-cam12 only; cam14-cam16, Warehouse_010, not used): "
           f"{len(rows)} samples, {min(online, default=0)}-{max(online, default=0)} of 12 cameras online; "
           + ("a tile counts as lit when its count is above N (the red bar shows at once)." if hold == 1 else
              f"a tile counts as lit after {hold} samples in a row above N."),
           "",
           f"| N | share of seconds with {LIT_RANGE[0]}-{LIT_RANGE[1]} tiles lit | tiles lit: fewest / usual / most "
           "| share with no tile lit |",
           "|---|---|---|---|"]
    for ln in lines:
        out.append(f"| {ln['n']} | {ln['share']:.0%} | {ln['min']} / {ln['median']} / {ln['max']} "
                   f"| {ln['none_lit']:.0%} |")
    out.append("")
    out.append(f"Suggested N (share at least {most:.0%}): "
               + (f"{rng[0]}-{rng[1]}" if rng else "none: no N lights 2-6 tiles most of the time"))
    return "\n".join(out) + "\n"


def collect(seconds: int, fetch: Callable[[], dict], clock: Callable[[], float] = time.monotonic,
            sleep: Callable[[float], None] = time.sleep, wall: Callable[[], float] = time.time,
            say: Callable[[str], None] = print) -> tuple[list[Row], list[tuple[float, dict]]]:
    """One sample a second for `seconds` seconds; a failed read leaves every camera blank for that second.
    Ctrl+C stops early and keeps what was read."""
    rows: list[Row] = []
    fps_rows: list[tuple[float, dict]] = []
    start = clock()
    try:
        for i in range(seconds):
            wait = start + i - clock()
            if wait > 0:
                sleep(wait)
            try:
                counts, fps = read_tiles(fetch())
            except Exception as e:  # noqa: BLE001 -- one bad read must not end a 5-minute run
                say(f"  read failed at {i} s: {type(e).__name__}: {e}")
                counts, fps = {cid: None for cid in W009}, {cid: None for cid in W009}
            t = wall()
            rows.append((t, counts))
            fps_rows.append((t, fps))
            if (i + 1) % 30 == 0:
                say(f"  {i + 1} / {seconds} s")
    except KeyboardInterrupt:
        say(f"  stopped after {len(rows)} s")
    return rows, fps_rows


def write_csv(path: Path, rows: list[tuple[float, dict]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["time", *W009])
        for t, vals in rows:
            w.writerow([f"{t:.1f}", *("" if vals.get(c) is None else vals[c] for c in W009)])


def read_samples(path: Path) -> list[Row]:
    rows: list[Row] = []
    with path.open(newline="", encoding="utf-8") as f:
        for rec in csv.DictReader(f):
            rows.append((float(rec["time"]),
                         {cid: (int(rec[cid]) if rec.get(cid) not in (None, "") else None) for cid in W009}))
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Warehouse_009 people per tile, to choose N for the spoken count rule "
                                             "(B18, #153). Run it on laptop 2 while the demo runs.")
    ap.add_argument("--seconds", type=int, default=300, help="how long to sample, one sample a second (default 300: "
                                                              "one 5-minute loop of the videos)")
    ap.add_argument("--url", default=DEFAULT_URL, help=f"the state URL (default {DEFAULT_URL})")
    ap.add_argument("--hold", type=int, default=1, help="samples in a row above N before a tile counts as lit (default 1: the red bar shows at once; 2: the 2 s wait of the alert event)")
    ap.add_argument("--most", type=float, default=0.5, help="share of seconds that counts as most of the time "
                                                            "(default 0.5)")
    ap.add_argument("--out", type=Path, default=None, help="folder for the files (default: a new folder under "
                                                           "<home>/b18_counts)")
    ap.add_argument("--from", dest="from_csv", type=Path, default=None,
                    help="recompute the table from a saved samples.csv instead of sampling")
    a = ap.parse_args(argv)
    if a.seconds < 1 or a.hold < 1 or not 0 < a.most <= 1:
        ap.error("--seconds and --hold must be at least 1, --most between 0 and 1")
    if a.from_csv:
        rows = read_samples(a.from_csv)
        text = render(rows, table(rows, a.hold), a.hold, a.most)
        print(text, end="")
        return 0 if rows else 1
    out = a.out or Path.home() / "b18_counts" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    print(f"Reading {a.url} once a second for {a.seconds} s (cam01-cam12 only); files go to {out}")
    rows, fps_rows = collect(a.seconds, lambda: fetch_state(a.url))
    if not rows:
        print("No sample was taken.")
        return 1
    write_csv(out / "samples.csv", rows)
    write_csv(out / "fps.csv", fps_rows)
    text = render(rows, table(rows, a.hold), a.hold, a.most)
    (out / "table.md").write_text(text, encoding="utf-8")
    print(text, end="")
    print(f"Saved samples.csv, table.md and fps.csv (fps: for the issue only) in {out}")
    if all(v is None for _, c in rows for v in c.values()):
        print("No Warehouse_009 camera was online: is laptop 1 streaming, and is this laptop 2?")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
