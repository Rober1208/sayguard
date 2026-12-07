"""Check demo footage before it goes to the demo laptops: a contact sheet, and the seam where the clip loops.

Laptop 1 plays each clip in a loop as a "camera", on a public stage. For every video it is given this script
1. samples a frame every --every seconds (default 10) into a contact sheet (one JPEG, every sampled frame
   with its time stamp), to pick the stretch to show and to see that nothing misleading is on screen;
2. measures the loop seam. The frame after the last one is the first one again; the seam is hard to see when
   the last and the first frame differ about as much as two neighbouring frames do. The ratio
   (last-to-first difference over the typical neighbour difference) is printed, and a ratio above
   --max-seam is reported. It is a rough measure: a clip that ends where it began has a ratio near 1.
No face check: the captain decided on 11/14 that the actors' faces are shown as they are (#44).

    python scripts/footage_check.py <video | folder>... [--every 10] [--out DIR] [--max-seam 3] [--strict]

Writes <out>/footage_check.json and <out>/<video name>_sheet.jpg (default out: <work dir>/footage/check).
Exit status: 0; with --strict, 1 when a video cannot be read or has a seam above the limit.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sayguard.config import work_dir  # noqa: E402

VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".avi", ".ts", ".m4v")
EVERY_S = 10.0
THUMB_WIDTH = 320          # one frame on the contact sheet
SHEET_COLUMNS = 4
SEAM_PAIRS = 40            # neighbouring-frame pairs measured for the "typical" difference
SEAM_WIDTH = 160           # frames are compared at this width, in grey
SEAM_FLOOR = 0.5           # grey levels: a still picture must not make every tiny jump a big ratio
MAX_SEAM_RATIO = 3.0

class FootageError(RuntimeError):
    """A problem the user can fix (no video to check, a bad option)."""


# ------------------------------------------------------------------ finding the videos
def iter_videos(paths: Iterable[str | Path]) -> list[Path]:
    """The video files in `paths`: a file as it is, a folder by its (sorted) files with a video extension."""
    out: list[Path] = []
    for item in map(Path, paths):
        if item.is_dir():
            out += sorted(p for p in item.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
        elif item.is_file():
            out.append(item)
        else:
            raise FootageError(f"not a file or folder: {item}")
    return out


def sample_times(duration_s: float, every_s: float) -> list[float]:
    """0, every, 2*every ... below the duration (always at least the first frame)."""
    if every_s <= 0:
        raise FootageError("--every must be above 0")
    n = int(duration_s // every_s) + (0 if duration_s % every_s == 0 and duration_s > 0 else 1)
    return [round(i * every_s, 3) for i in range(n)]


# ------------------------------------------------------------------ reading a video
def _gray_small(frame: np.ndarray) -> np.ndarray:
    h, w = frame.shape[:2]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (SEAM_WIDTH, max(1, round(h * SEAM_WIDTH / w)))).astype(np.float32)


def _read_at(cap: cv2.VideoCapture, index: int) -> np.ndarray | None:
    cap.set(cv2.CAP_PROP_POS_FRAMES, index)
    ok, frame = cap.read()
    return frame if ok else None


def seam(cap: cv2.VideoCapture, frames: int) -> dict:
    """How different the last frame is from the first, against how different neighbouring frames are."""
    first, last = _read_at(cap, 0), _read_at(cap, frames - 1)
    if first is None or last is None or frames < 3:
        return {"ratio": None, "note": "could not read the first and last frame"}
    diffs = []
    for i in np.linspace(0, frames - 2, min(SEAM_PAIRS, frames - 1)).astype(int):
        a = _read_at(cap, int(i))
        ok, b = cap.read()
        if a is not None and ok:
            diffs.append(float(np.abs(_gray_small(a) - _gray_small(b)).mean()))
    if not diffs:
        return {"ratio": None, "note": "could not read neighbouring frames"}
    typical = float(np.median(diffs))
    jump = float(np.abs(_gray_small(last) - _gray_small(first)).mean())
    return {"ratio": round(jump / max(typical, SEAM_FLOOR), 2), "jump": round(jump, 2), "typical": round(typical, 2)}


def contact_sheet(tiles: Sequence[tuple[float, np.ndarray]]) -> np.ndarray:
    """A grid of (time, frame): each frame THUMB_WIDTH wide, the time in the corner."""
    thumbs = []
    for t, frame in tiles:
        h, w = frame.shape[:2]
        k = THUMB_WIDTH / w if w != THUMB_WIDTH else 1.0
        thumb = cv2.resize(frame, (THUMB_WIDTH, max(1, round(h * k)))) if k != 1.0 else frame.copy()
        label = f"{t:g}s"
        cv2.putText(thumb, label, (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(thumb, label, (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        thumbs.append(thumb)
    cell_h = max(t.shape[0] for t in thumbs)
    cols = min(SHEET_COLUMNS, len(thumbs))
    rows = -(-len(thumbs) // cols)
    sheet = np.zeros((rows * cell_h, cols * THUMB_WIDTH, 3), np.uint8)
    for i, thumb in enumerate(thumbs):
        r, c = divmod(i, cols)
        sheet[r * cell_h:r * cell_h + thumb.shape[0], c * THUMB_WIDTH:(c + 1) * THUMB_WIDTH] = thumb
    return sheet


def save_jpeg(path: Path, image: np.ndarray) -> None:
    """cv2.imwrite cannot write a path with non-ASCII letters on Windows; this can."""
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise FootageError(f"could not encode {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    buf.tofile(str(path))


def check_video(path: Path, every_s: float, out_dir: Path) -> dict:
    """One video's entry of the report. A video that cannot be read gets {"file", "error"} only."""
    cap = cv2.VideoCapture(str(path))
    try:
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        if not cap.isOpened() or frames <= 0 or fps <= 0:
            return {"file": path.name, "error": "cannot be opened, or holds no frames"}
        duration = frames / fps
        tiles = []
        orig_w = orig_h = 0
        for t in sample_times(duration, every_s):
            frame = _read_at(cap, min(round(t * fps), frames - 1))
            if frame is None:
                continue
            if not orig_w:
                orig_h, orig_w = frame.shape[:2]
            h, w = frame.shape[:2]
            k = THUMB_WIDTH / w
            tiles.append((t, cv2.resize(frame, (THUMB_WIDTH, max(1, round(h * k))))))   # shrunk at once: a long clip's frames are not all kept
        if not tiles:
            return {"file": path.name, "error": "no frame could be read"}
        sheet = out_dir / f"{path.stem}_sheet.jpg"
        save_jpeg(sheet, contact_sheet(tiles))
        return {"file": path.name, "duration_s": round(duration, 1), "fps": round(fps, 2), "size": [orig_w, orig_h],
                "sampled": [t for t, _ in tiles],
                "sheet": sheet.name, "seam": seam(cap, frames)}
    finally:
        cap.release()


def problems(entry: dict, max_seam: float) -> list[str]:
    """What is wrong with one report entry, in words; empty when nothing needs a person's attention."""
    if "error" in entry:
        return [entry["error"]]
    out = []
    ratio = entry["seam"].get("ratio")
    if ratio is None:
        out.append("loop seam not measured: " + entry["seam"].get("note", ""))
    elif ratio > max_seam:
        out.append(f"loop seam ratio {ratio} is above {max_seam:g}")
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("videos", nargs="+", help="video files or folders of them")
    p.add_argument("--every", type=float, default=EVERY_S, help="seconds between sampled frames (default 10)")
    p.add_argument("--out", type=Path, help="folder for the report and the sheets (default <work dir>/footage/check)")
    p.add_argument("--max-seam", type=float, default=MAX_SEAM_RATIO, help="report a seam ratio above this (default 3)")
    p.add_argument("--strict", action="store_true", help="exit 1 when anything is reported")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        videos = iter_videos(args.videos)
        if not videos:
            raise FootageError("no video found in " + ", ".join(args.videos))
        sample_times(1.0, args.every)           # a bad --every stops here, before any video is opened
    except FootageError as e:
        print(f"footage_check: {e}", file=sys.stderr)
        return 2
    out_dir = args.out or work_dir() / "footage" / "check"
    entries = [check_video(v, args.every, out_dir) for v in videos]
    report = {"every_s": args.every, "max_seam": args.max_seam, "videos": entries}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "footage_check.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    flagged = 0
    for e in entries:
        why = problems(e, args.max_seam)
        flagged += bool(why)
        seam_text = "" if "error" in e else f"  seam {e['seam'].get('ratio')}"
        print(f"{e['file']:40s} {'; '.join(why) if why else 'ok'}{seam_text}")
    print(f"{len(entries)} video(s), {flagged} need a look; sheets and footage_check.json are in {out_dir}")
    return 1 if args.strict and flagged else 0


if __name__ == "__main__":
    sys.exit(main())
