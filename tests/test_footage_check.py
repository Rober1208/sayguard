"""scripts/footage_check.py on small synthetic videos (no real footage): sampling, the contact sheet, the seam
measure, the report and the exit status."""
from __future__ import annotations

import importlib.util
import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

SPEC = importlib.util.spec_from_file_location("footage_check", Path(__file__).resolve().parents[1] / "scripts" / "footage_check.py")
fc = importlib.util.module_from_spec(SPEC)
sys.modules["footage_check"] = fc
SPEC.loader.exec_module(fc)

W, H, FPS = 160, 90, 5


def write_video(path: Path, frames: list[np.ndarray], fps: int = FPS) -> Path:
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (frames[0].shape[1], frames[0].shape[0]))
    assert out.isOpened()
    for f in frames:
        out.write(f)
    out.release()
    return path


def frame(background: int, x: int) -> np.ndarray:
    img = np.full((H, W, 3), background, np.uint8)
    cv2.rectangle(img, (x, 30), (x + 20, 60), (30, 200, 60), -1)         # something that moves
    return img


@pytest.fixture
def looping(tmp_path):
    """The square goes round once and ends where it began: the seam is as smooth as any two frames."""
    n = 150
    return write_video(tmp_path / "loop.avi", [frame(60, round(70 + 50 * math.sin(2 * math.pi * i / n))) for i in range(n)])


@pytest.fixture
def cut(tmp_path):
    """A dark scene and then a bright one: the last frame is nothing like the first."""
    return write_video(tmp_path / "cut.avi", [frame(40 if i < 75 else 200, 20 + i % 100) for i in range(150)])


# ------------------------------------------------------------------ sampling and finding videos
@pytest.mark.parametrize("duration, every, want", [
    (25, 10, [0, 10, 20]),
    (20, 10, [0, 10]),                 # the end of the video is not a sample
    (5, 10, [0]),
    (0.4, 10, [0]),
    (0, 10, [0]),
    (3, 1.5, [0, 1.5]),
])
def test_sample_times(duration, every, want):
    assert fc.sample_times(duration, every) == want


def test_a_sample_step_of_zero_or_less_is_refused():
    with pytest.raises(fc.FootageError):
        fc.sample_times(30, 0)


def test_iter_videos_takes_files_and_folders_in_order(tmp_path):
    for name in ("b.mp4", "a.AVI", "notes.txt", "c.mkv"):
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    lone = tmp_path / "sub" / "z.mp4"
    lone.write_bytes(b"x")
    assert [p.name for p in fc.iter_videos([tmp_path])] == ["a.AVI", "b.mp4", "c.mkv"]
    assert fc.iter_videos([lone, tmp_path / "b.mp4"]) == [lone, tmp_path / "b.mp4"]
    with pytest.raises(fc.FootageError):
        fc.iter_videos([tmp_path / "missing.mp4"])


# ------------------------------------------------------------------ the sheet
def test_contact_sheet_is_a_grid_with_times():
    plain = np.full((H, W, 3), 80, np.uint8)
    tiles = [(i * 10.0, plain) for i in range(5)]
    sheet = fc.contact_sheet(tiles)
    tile_h = round(H * fc.THUMB_WIDTH / W)
    assert sheet.shape == (2 * tile_h, 4 * fc.THUMB_WIDTH, 3)             # four columns, a second row for the fifth
    assert (sheet[tile_h:, fc.THUMB_WIDTH:] == 0).all()                   # unused cells stay empty
    assert (sheet[:tile_h, :fc.THUMB_WIDTH] > 200).any()                  # the time stamp is written on each tile


# ------------------------------------------------------------------ the loop seam
def test_a_clip_that_ends_where_it_began_has_a_small_seam_ratio(looping):
    cap = cv2.VideoCapture(str(looping))
    s = fc.seam(cap, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    assert s["ratio"] is not None and s["ratio"] < fc.MAX_SEAM_RATIO


def test_a_hard_cut_between_the_last_and_first_frame_is_a_large_seam_ratio(cut):
    cap = cv2.VideoCapture(str(cut))
    s = fc.seam(cap, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    assert s["ratio"] > 10 * fc.MAX_SEAM_RATIO


def test_the_typical_difference_is_the_median_so_a_few_flashes_do_not_hide_a_seam(tmp_path):
    flashes = write_video(tmp_path / "flash.avi", [np.full((H, W, 3), 200 if i % 8 == 0 else 40, np.uint8) for i in range(100)])
    cap = cv2.VideoCapture(str(flashes))
    s = fc.seam(cap, 100)                                   # first frame bright, last one dark; a quarter of the pairs jump
    assert s["typical"] < 5 and s["ratio"] > 100


class FakeCap:
    """Hands out `frames[i]` for the positions in `readable` and nothing for the rest."""

    def __init__(self, frames, readable):
        self.frames, self.readable, self.pos = frames, set(readable), 0

    def set(self, prop, value):
        self.pos = int(value)
        return True

    def read(self):
        ok = self.pos in self.readable
        frame = self.frames[self.pos] if ok else None
        self.pos += 1
        return ok, frame


def test_a_clip_whose_neighbouring_frames_cannot_be_read_has_no_ratio():
    frames = [np.full((H, W, 3), 50, np.uint8)] * 20
    s = fc.seam(FakeCap(frames, readable={0, 19}), 20)
    assert s["ratio"] is None and "neighbouring" in s["note"]


def test_a_picture_that_never_changes_does_not_divide_by_zero(tmp_path):
    still = write_video(tmp_path / "still.avi", [frame(90, 50)] * 30)
    cap = cv2.VideoCapture(str(still))
    s = fc.seam(cap, 30)
    assert s["ratio"] is not None and s["ratio"] < 1


def test_a_clip_of_two_frames_has_no_seam_to_measure(tmp_path):
    short = write_video(tmp_path / "two.avi", [frame(60, 10), frame(60, 90)])
    cap = cv2.VideoCapture(str(short))
    assert fc.seam(cap, 2)["ratio"] is None
    entry = {"file": "two.avi", "seam": {"ratio": None, "note": "could not read"}}
    assert fc.problems(entry, 3.0) == ["loop seam not measured: could not read"]


# ------------------------------------------------------------------ one video, and the whole run
def test_check_video_samples_the_frames_and_makes_the_sheet(tmp_path, looping):
    entry = fc.check_video(looping, 10.0, tmp_path / "out")
    assert entry["sampled"] == [0, 10, 20] and entry["duration_s"] == 30.0 and entry["size"] == [W, H]
    assert "faces" not in entry and (tmp_path / "out" / "loop_sheet.jpg").is_file()
    assert fc.problems(entry, fc.MAX_SEAM_RATIO) == []


@pytest.mark.parametrize("count, fps", [(0, 25.0), (100, 0.0)])
def test_a_capture_that_opens_but_holds_no_frames_or_has_no_rate_is_an_error(monkeypatch, tmp_path, count, fps):
    class Opened:
        def __init__(self, path):
            pass

        def isOpened(self):
            return True

        def get(self, prop):
            return count if prop == cv2.CAP_PROP_FRAME_COUNT else fps

        def release(self):
            pass

    monkeypatch.setattr(fc.cv2, "VideoCapture", Opened)
    entry = fc.check_video(tmp_path / "x.mp4", 10.0, tmp_path / "out")
    assert entry == {"file": "x.mp4", "error": "cannot be opened, or holds no frames"}


def test_a_file_that_is_not_a_video_is_reported_not_raised(tmp_path):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video at all")
    entry = fc.check_video(junk, 10.0, tmp_path / "out")
    assert set(entry) == {"file", "error"} and fc.problems(entry, 3.0) == [entry["error"]]


def run_main(tmp_path, videos, *extra):
    out = tmp_path / "report"
    return fc.main([*map(str, videos), "--out", str(out), *extra]), out


def test_main_writes_the_report_and_the_sheets(tmp_path, looping, cut, capsys):
    code, out = run_main(tmp_path, [tmp_path])                                   # folder: both videos
    assert code == 0                                                             # not --strict
    report = json.loads((out / "footage_check.json").read_text(encoding="utf-8"))
    assert [v["file"] for v in report["videos"]] == ["cut.avi", "loop.avi"] and "detector" not in report
    assert (out / "cut_sheet.jpg").is_file() and (out / "loop_sheet.jpg").is_file()
    text = capsys.readouterr().out
    assert "cut.avi" in text and "loop seam ratio" in text and "2 video(s), 1 need a look" in text


def test_strict_fails_on_a_report_and_passes_a_clean_run(tmp_path, looping, cut):
    assert run_main(tmp_path, [cut], "--strict")[0] == 1                          # seam above the limit
    assert run_main(tmp_path, [looping], "--strict")[0] == 0
    assert run_main(tmp_path, [looping], "--max-seam", "0.1", "--strict")[0] == 1


def test_a_video_that_cannot_be_read_counts_as_a_problem_in_strict(tmp_path, looping, capsys):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video at all")
    code, out = run_main(tmp_path, [junk, looping], "--strict")
    assert code == 1
    assert "1 need a look" in capsys.readouterr().out
    assert json.loads((out / "footage_check.json").read_text(encoding="utf-8"))["videos"][0]["file"] == "junk.mp4"


def test_main_stops_on_bad_arguments(tmp_path, looping, capsys):
    assert run_main(tmp_path, [looping], "--every", "0")[0] == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    assert run_main(tmp_path, [empty])[0] == 2
    assert run_main(tmp_path, [tmp_path / "nope.mp4"])[0] == 2
    assert "footage_check:" in capsys.readouterr().err
