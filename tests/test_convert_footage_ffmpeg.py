"""scripts/convert_footage.py with the real ffmpeg: the commands it builds have to be accepted and make what they say.

Skipped on a PC without ffmpeg and ffprobe (CI installs them). Uses a 6 s synthetic test picture and the CPU encoders,
so it needs no GPU; NVENC is only asked whether it works, whatever the answer."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")
pytestmark = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="needs ffmpeg and ffprobe on PATH")

SPEC = importlib.util.spec_from_file_location("convert_footage", Path(__file__).resolve().parents[1] / "scripts" / "convert_footage.py")
cf = importlib.util.module_from_spec(SPEC)
sys.modules["convert_footage"] = cf
SPEC.loader.exec_module(cf)

LOOP = {"min_loop_s": 12.0, "crossfade_s": 1.0, "fps": 25.0}        # a 6 s cut: loop 5 s, three repeats = 15 s
CPU = {"h264": "libx264", "h265": "libx265"}


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    path = tmp_path_factory.mktemp("src") / "src.mp4"
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=6",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def clip(source, **over):
    return {"id": "t01", "mode": "hardhat", "camera": "Test", "source": str(source), "source_url": "https://example.org/x",
            "license": "test", "license_url": "https://example.org/l", "attribution": "test", "use": "any", **over}


@pytest.fixture(scope="module")
def made(source, tmp_path_factory):
    out = tmp_path_factory.mktemp("out")
    entries = cf.convert_clip(clip(source), LOOP, ["720p_h264", "720p_h265"], CPU, out, Path(FFMPEG), Path(FFPROBE))
    return out, entries


def ffprobe(path, *args):
    r = subprocess.run([FFPROBE, "-v", "error", *args, str(path)], capture_output=True, text=True, check=True)
    return r.stdout.strip()


def test_both_formats_are_made_and_verified(made):
    out, entries = made
    assert [(e["format"], e["status"]) for e in entries] == [("720p_h264", "made"), ("720p_h265", "made")]
    for e, codec in zip(entries, ("h264", "hevc")):
        info = cf.probe(Path(FFPROBE), out / e["file"])
        assert (info["codec"], info["width"], info["height"]) == (codec, 1280, 720)
        assert info["duration"] == pytest.approx(15.0, abs=0.3) and info["fps"] == pytest.approx(25.0)
    assert not list(out.glob("*/*.part.mp4")) and not (out / "_loops" / "t01.mp4").exists()


@pytest.mark.parametrize("name", ["720p_h264", "720p_h265"])
def test_the_file_decodes_cleanly_has_no_sound_and_a_key_frame_every_two_seconds(made, name):
    out, _ = made
    path = out / name / "t01.mp4"
    r = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, text=True)
    assert r.returncode == 0 and r.stderr.strip() == ""
    assert ffprobe(path, "-select_streams", "a", "-show_entries", "stream=codec_type", "-of", "csv=p=0") == ""
    # one value per line; newer ffprobe versions end a csv frame row with a comma ("0.000000,"), hence strip(",")
    times = [float(t.strip(",")) for t in ffprobe(path, "-select_streams", "v:0", "-skip_frame", "nokey", "-show_entries", "frame=pts_time",
                                                  "-of", "default=noprint_wrappers=1:nokey=1").split()]
    assert times[0] == 0 and len(times) >= 7
    assert all(1.9 <= b - a <= 2.05 for a, b in zip(times, times[1:-1]))


def test_h264_has_no_b_frames(made):
    out, _ = made
    assert ffprobe(out / "720p_h264" / "t01.mp4", "-select_streams", "v:0", "-show_entries", "stream=has_b_frames", "-of", "csv=p=0") == "0"


def test_a_second_run_keeps_the_good_files(made, source):
    out, _ = made
    again = cf.convert_clip(clip(source), LOOP, ["720p_h264"], CPU, out, Path(FFMPEG), Path(FFPROBE))
    assert [e["status"] for e in again] == ["kept"]


def test_the_1080p_file_runs(source, tmp_path):
    entries = cf.convert_clip(clip(source), {**LOOP, "min_loop_s": 5.0}, ["1080p_h264"], CPU, tmp_path, Path(FFMPEG), Path(FFPROBE))
    assert entries[0]["status"] == "made"
    info = cf.probe(Path(FFPROBE), tmp_path / "1080p_h264" / "t01.mp4")
    assert (info["width"], info["height"]) == (1920, 1080) and info["duration"] == pytest.approx(5.0, abs=0.3)


def test_the_caption_is_drawn_in_the_top_right_corner_only(source, tmp_path):
    """The real ffmpeg accepts the escaped drawtext (colon, comma) and the text lands top right, not elsewhere."""
    import numpy as np

    def first_frame(caption):
        folder = tmp_path / ("with" if caption else "without")
        cf.convert_clip(clip(source), {**LOOP, "min_loop_s": 5.0}, ["720p_h264"], CPU, folder, Path(FFMPEG), Path(FFPROBE), caption=caption)
        r = subprocess.run([FFMPEG, "-v", "error", "-i", str(folder / "720p_h264" / "t01.mp4"), "-frames:v", "1", "-pix_fmt", "gray",
                            "-f", "rawvideo", "-"], capture_output=True, check=True)
        return np.frombuffer(r.stdout, np.uint8).reshape(720, 1280).astype(int)

    changed = np.abs(first_frame("Simulated scene: Mixkit stock footage, actors") - first_frame(None)) > 30
    assert changed[:60, 640:].mean() > 0.2                     # the box and its text, top right
    assert changed[100:, :].mean() < 0.01 and changed[:60, :400].mean() < 0.01


def test_the_loop_point_is_crossfaded_not_cut(source, tmp_path):
    """The picture changes from the last frame to the first by no more than between neighbouring frames.

    Measured with ffmpeg 9.0.2 on this 6 s moving test picture: with the crossfade the seam is 4.9 against a median of 6.3
    between neighbours; with `crossfade_s: 0` (a hard cut) it is 12.4, twice the median. The limit sits between the two."""
    import cv2
    import numpy as np

    def seam_and_median(crossfade_s, folder):
        cf.convert_clip(clip(source), {**LOOP, "min_loop_s": 5.0, "crossfade_s": crossfade_s}, ["720p_h264"], CPU, folder, Path(FFMPEG), Path(FFPROBE))
        cap = cv2.VideoCapture(str(folder / "720p_h264" / "t01.mp4"))
        frames = []
        while True:
            ok, f = cap.read()
            if not ok:
                break
            frames.append(cv2.resize(f, (160, 90)).astype(np.float32))
        diffs = [float(np.abs(a - b).mean()) for a, b in zip(frames, frames[1:])]
        return len(frames), float(np.abs(frames[-1] - frames[0]).mean()), float(np.median(diffs))

    n, seam, median = seam_and_median(1.0, tmp_path / "faded")
    assert n >= 120 and seam < 1.3 * median
    n, cut_seam, cut_median = seam_and_median(0.0, tmp_path / "cut")
    assert cut_seam > 1.5 * cut_median          # the same check does fail on a hard cut, so it proves something


def test_main_runs_end_to_end_with_the_real_tools(source, tmp_path, capsys):
    import yaml
    cfg = tmp_path / "demo.yaml"
    cfg.write_text(yaml.safe_dump({"loop": LOOP, "clips": [clip(source)]}), encoding="utf-8")
    out = tmp_path / "out"
    assert cf.main(["--config", str(cfg), "--out", str(out), "--formats", "720p_h264", "--encoder", "cpu"]) == 0
    files = json.loads((out / "convert_manifest.json").read_text(encoding="utf-8"))["files"]
    assert [(f["id"], f["format"], f["encoder"], f["status"]) for f in files] == [("t01", "720p_h264", "libx264", "made")]


def test_asking_whether_nvenc_works_gives_an_answer_not_an_error():
    ffmpeg = Path(FFMPEG)
    assert isinstance(cf.nvenc_works(ffmpeg, "h264"), bool)
    assert set(cf.choose_encoders(ffmpeg, "auto", ["h264", "h265"]).values()) <= {"libx264", "h264_nvenc", "libx265", "hevc_nvenc"}
