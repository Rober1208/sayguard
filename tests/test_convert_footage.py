"""scripts/convert_footage.py without ffmpeg: the config checks, the loop plan, the ffmpeg commands it builds and the
bookkeeping around them. ffmpeg and ffprobe are replaced by a stand-in `run`; the commands themselves are checked as
text, so they still have to be tried once on a PC that has ffmpeg (the PR says so)."""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("convert_footage", ROOT / "scripts" / "convert_footage.py")
cf = importlib.util.module_from_spec(SPEC)
sys.modules["convert_footage"] = cf
SPEC.loader.exec_module(cf)


def clip(cid="hh01", **over):
    base = {"id": cid, "mode": "hardhat", "camera": "Gate", "source": "@work/videos/raw/x.mp4",
            "source_url": "https://example.org/x", "license": "Some licence", "license_url": "https://example.org/licence",
            "attribution": "Credit line", "use": "any"}
    return {**base, **over}


def config(*clips, formats=None, **loop):
    data = {"loop": loop, "clips": list(clips) or [clip()]}
    if formats is not None:
        data["formats"] = formats
    return data


def problems(*clips, formats=None, **loop):
    return cf.check_config(config(*clips, formats=formats, **loop))


# ------------------------------------------------------------------ the config
def test_a_complete_clip_passes():
    assert problems() == []


def test_the_real_config_loads():
    cfg = cf.load_config()
    assert cfg["loop"] == {"min_loop_s": 300, "crossfade_s": 1.0, "fps": 25} and cfg["formats"] == ["720p_h264"]
    assert cfg["caption"] == "Simulated scene: Mixkit stock footage, actors"
    assert [c["id"] for c in cfg["clips"]] == [f"cam{n:02d}" for n in range(1, 9)]


@pytest.mark.parametrize("key", cf.REQUIRED)
def test_every_required_field_is_required(key):
    c = clip()
    del c[key]
    assert any(f"'{key}' is missing" in p for p in problems(c))
    assert any(f"'{key}' is missing" in p for p in problems(clip(**{key: "  "})))


@pytest.mark.parametrize("data", [None, [], {}, {"clips": []}, {"clips": "x"}])
def test_a_config_without_clips_is_refused(data):
    assert cf.check_config(data)


def test_id_rules():
    assert any("used twice" in p for p in problems(clip("a1"), clip("a1")))
    assert any("lower-case" in p for p in problems(clip("Bad Id")))
    assert any("lower-case" in p for p in problems(clip("1abc")))


@pytest.mark.parametrize("key, value", [("mode", "cctv"), ("use", "anywhere")])
def test_values_come_from_the_known_sets(key, value):
    assert any(f"{key} must be one of" in p for p in problems(clip(**{key: value})))


def test_source_and_licence_addresses_must_be_https():
    assert any("source_url must be an https" in p for p in problems(clip(source_url="http://example.org/x")))
    assert any("license_url must be an https" in p for p in problems(clip(license_url="mixkit.co/license")))


@pytest.mark.parametrize("over", [{"start_s": -1}, {"start_s": "0"}, {"length_s": 0}, {"length_s": "x"}, {"fps": 0}, {"fps": True}])
def test_times_and_rates_must_be_numbers_in_range(over):
    assert problems(clip(**over))


def test_loop_settings_are_checked():
    assert problems(min_loop_s=0) and problems(fps=-1) and problems(crossfade_s=-1) and problems(min_loop_s="long")
    assert problems(crossfade_s=0) == []


def test_a_retained_test_scene_must_say_demo_laptops_only():
    scene = "@work/datasets/smartspaces/train/Warehouse_013/videos/Camera_0000.mp4"
    assert any("demo laptops" in p for p in problems(clip(source=scene)))
    assert problems(clip(source=scene, use="demo-laptops-only")) == []
    assert problems(clip(source=scene.replace("013", "012"))) == []              # a validation scene: no such rule


def test_sync_groups_must_share_their_cut():
    a, b = clip("w1", group="g", start_s=0, length_s=60, fps=30), clip("w2", group="g", start_s=0, length_s=60, fps=30)
    assert problems(a, b) == []
    assert any("played in sync" in p for p in problems(a, {**b, "length_s": 90}))
    assert any("played in sync" in p for p in problems(a, {**b, "start_s": 5}))
    assert any("played in sync" in p for p in problems(a, {**b, "fps": 25}))
    assert problems(a, {**b, "group": "other", "length_s": 90}) == []


def test_formats_are_checked():
    assert problems(formats=["720p_h264", "1080p_h265"]) == [] and problems(clip(extra_formats=["720p_h265"])) == []
    for bad in ([], ["720p_vp9"], "720p_h264", [720]):
        assert any("formats must be a non-empty list" in p for p in problems(formats=bad)), bad
    for bad in (["4k_h264"], "720p_h265", None):
        assert any("extra_formats must be a list" in p for p in problems(clip(extra_formats=bad))), bad


def test_a_caption_must_be_text():
    assert cf.check_config({**config(), "caption": "Simulated"}) == []
    assert any("caption must be text" in p for p in cf.check_config({**config(), "caption": 3}))


def test_the_formats_of_a_clip_are_the_configs_plus_its_own_unless_overridden():
    cfg = {"formats": ["720p_h264"]}
    assert cf.clip_formats(cfg, clip()) == ["720p_h264"]
    assert cf.clip_formats(cfg, clip(extra_formats=["720p_h265", "720p_h264"])) == ["720p_h264", "720p_h265"]   # each once
    assert cf.clip_formats(cfg, clip(extra_formats=["720p_h265"]), ["1080p_h264"]) == ["1080p_h264"]


def test_load_config_lists_every_problem_and_fills_the_loop_settings(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(config(clip(mode="x"), clip("b", use="y"))), encoding="utf-8")
    with pytest.raises(cf.FootageError, match="2 problem") as e:
        cf.load_config(bad)
    assert "mode must be" in str(e.value) and "use must be" in str(e.value)
    ok = tmp_path / "ok.yaml"
    ok.write_text(yaml.safe_dump(config(clip(), crossfade_s=2)), encoding="utf-8")
    assert cf.load_config(ok)["loop"] == {"min_loop_s": 60.0, "crossfade_s": 2, "fps": 25.0}
    assert cf.load_config(ok)["formats"] == ["720p_h264"]                         # the default when the file names none
    with pytest.raises(cf.FootageError, match="cannot read"):
        cf.load_config(tmp_path / "nope.yaml")
    junk = tmp_path / "junk.yaml"
    junk.write_text("a: [", encoding="utf-8")
    with pytest.raises(cf.FootageError, match="cannot read"):
        cf.load_config(junk)


# ------------------------------------------------------------------ planning
def test_the_loop_is_the_cut_minus_the_crossfade_and_is_repeated_to_the_minimum():
    p = cf.plan_loop(30.0, 0, None, 1.0, 60.0, 25.0)
    assert (p.start_s, p.end_s, p.loop_s, p.repeats, p.total_s) == (0, 30.0, 29.0, 3, 87.0)
    p = cf.plan_loop(300.0, 10, 120, 1.0, 60.0, 30.0)
    assert (p.start_s, p.end_s, p.loop_s, p.repeats, p.total_s) == (10, 130, 119.0, 1, 119.0)
    assert cf.plan_loop(61.0, 0, None, 1.0, 60.0, 25).repeats == 1               # a loop of exactly the minimum is not repeated
    assert cf.plan_loop(61.0, 0, None, 0.0, 60.0, 25).loop_s == 61.0             # no crossfade: the whole cut loops


def test_a_cut_that_is_too_short_or_runs_past_the_clip_is_refused():
    with pytest.raises(cf.FootageError, match="too short"):
        cf.plan_loop(2.5, 0, None, 1.0, 60, 25)
    cf.plan_loop(3.0, 0, None, 1.0, 60, 25)                                       # 2 x 1 + 1 s is enough
    with pytest.raises(cf.FootageError, match="lasts 20"):
        cf.plan_loop(20.0, 10, 15, 1.0, 60, 25)


# ------------------------------------------------------------------ the filter graph and the commands
def test_the_graph_crossfades_the_end_into_the_start():
    plan = cf.plan_loop(30.0, 5, 20, 1.5, 60, 25)                                 # cut 5 s .. 25 s
    g = cf.loop_graph(plan, (1920, 1080))
    assert g.startswith("[0:v]fps=25[v0];[v0]split[sa][sb];")
    # fps after setpts: ffmpeg 7.0's xfade refuses a stream without a frame rate
    assert "[sa]trim=start=6.5:end=25,setpts=PTS-STARTPTS,fps=25[a]" in g       # the body: after the faded part
    assert "[sb]trim=start=5:end=6.5,setpts=PTS-STARTPTS,fps=25[b]" in g        # the head that the end fades into
    assert "xfade=transition=fade:duration=1.5:offset=17" in g                    # 20 - 2 x 1.5
    assert g.endswith("[x]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[out]")


def test_the_caption_is_burned_in_top_right_after_the_scaling_with_its_colon_and_comma_escaped():
    plan = cf.plan_loop(30.0, 0, None, 1.0, 60, 25)
    g = cf.loop_graph(plan, (1920, 1080), "Simulated scene: stock, actors 100%", "C:/Windows/Fonts/arial.ttf")
    tail = g.split(";")[-1]
    assert tail.startswith("[x]scale=1920:1080:") and tail.endswith(",format=yuv420p[out]")
    assert "setsar=1,drawtext=fontfile=C\\\\:/Windows/Fonts/arial.ttf:" in tail
    assert "text=Simulated scene\\\\: stock\\, actors 100\\\\\\\\%:fontsize=43:" in tail    # 4 % of 1080; % is escaped for drawtext too
    assert "x=w-tw-21:y=21" in tail                                               # the top right corner
    assert "drawtext" not in cf.loop_graph(plan, (1920, 1080))                    # no caption, no text
    assert "fontfile" not in cf.loop_graph(plan, (1920, 1080), "x", None)         # no font file: ffmpeg's own


def test_without_a_crossfade_the_graph_only_cuts():
    g = cf.loop_graph(cf.plan_loop(30, 0, None, 0.0, 60, 25), (1280, 720))
    assert "xfade" not in g and "[v0]trim=start=0:end=30,setpts=PTS-STARTPTS[x]" in g and "pad=1280:720" in g


def test_the_loop_command_makes_one_constant_rate_silent_working_copy(tmp_path):
    cmd = cf.loop_command(Path("ffmpeg"), tmp_path / "in.mp4", "GRAPH", tmp_path / "loop.mp4", 25)
    assert cmd[0] == "ffmpeg" and cmd[cmd.index("-i") + 1] == str(tmp_path / "in.mp4")
    assert cmd[cmd.index("-filter_complex") + 1] == "GRAPH" and cmd[cmd.index("-map") + 1] == "[out]"
    assert "-an" in cmd and cmd[cmd.index("-r") + 1] == "25" and cmd[-1] == str(tmp_path / "loop.mp4")
    assert cmd[cmd.index("-c:v") + 1] == "libx264" and cmd[cmd.index("-crf") + 1] == "12"      # near lossless: it is encoded again


@pytest.mark.parametrize("fmt, encoder, codec_flags", [
    ("1080p_h264", "libx264", ["-c:v", "libx264"]),
    ("720p_h265", "libx265", ["-c:v", "libx265", "-tag:v", "hvc1"]),
    ("1080p_h264", "h264_nvenc", ["-c:v", "h264_nvenc", "-rc", "vbr"]),
    ("720p_h265", "hevc_nvenc", ["-c:v", "hevc_nvenc", "-tag:v", "hvc1"]),
])
def test_format_commands_for_each_encoder(tmp_path, fmt, encoder, codec_flags):
    plan = cf.plan_loop(30, 0, None, 1.0, 60, 25)                                 # loop 29 s, 3 repeats, 87 s
    cmd = cf.format_command(Path("ffmpeg"), tmp_path / "loop.mp4", plan, fmt, encoder, tmp_path / "out.mp4")
    for flag, nxt in zip(codec_flags[::2], codec_flags[1::2]):
        assert cmd[cmd.index(flag) + 1] == nxt
    assert cmd[cmd.index("-stream_loop") + 1] == "2" and cmd.index("-stream_loop") < cmd.index("-i")
    assert cmd[cmd.index("-t") + 1] == "87" and "-an" in cmd
    assert "bframes=0" in " ".join(cmd) if encoder == "libx265" else cmd[cmd.index("-bf") + 1] == "0"       # no B-frames
    assert "-g 50" in " ".join(cmd) or "keyint=50" in " ".join(cmd)                # a key frame every 2 s at 25 fps
    resolution = fmt.split("_")[0]
    kbps = cf.BITRATE_K[(resolution, fmt.split("_")[1])]
    assert cmd[cmd.index("-maxrate") + 1] == f"{kbps}k" and cmd[cmd.index("-bufsize") + 1] == f"{2 * kbps}k"
    assert ("-vf" in cmd) == (resolution == "720p")
    if resolution == "720p":
        assert cmd[cmd.index("-vf") + 1] == "scale=1280:720:flags=lanczos"
    assert cmd[-3:] == ["-f", "mp4", str(tmp_path / "out.mp4")] and "+faststart" in cmd


def test_a_loop_that_is_not_repeated_has_no_stream_loop(tmp_path):
    plan = cf.plan_loop(300, 0, 120, 1.0, 60, 30)
    assert "-stream_loop" not in cf.format_command(Path("ffmpeg"), tmp_path / "l.mp4", plan, "1080p_h264", "libx264", tmp_path / "o.mp4")


def test_the_x265_gop_follows_the_frame_rate():
    args = cf.encoder_args("1080p", "h265", "libx265", 30)
    assert "keyint=60:min-keyint=60:scenecut=0:open-gop=0:bframes=0" in args[args.index("-x265-params") + 1]
    args = cf.encoder_args("1080p", "h264", "libx264", 30)
    assert args[args.index("-g") + 1] == "60" and args[args.index("-keyint_min") + 1] == "60" and args[args.index("-sc_threshold") + 1] == "0"
    args = cf.encoder_args("1080p", "h264", "h264_nvenc", 30)
    assert args[args.index("-no-scenecut") + 1] == "1" and args[args.index("-forced-idr") + 1] == "1"
    args = cf.encoder_args("1080p", "h265", "hevc_nvenc", 30)
    assert args[args.index("-no-scenecut") + 1] == "1" and args[args.index("-forced-idr") + 1] == "1"
    with pytest.raises(cf.FootageError):
        cf.encoder_args("1080p", "h264", "mpeg4", 25)


def test_verify_output():
    plan = cf.plan_loop(30, 0, None, 1.0, 60, 25)                                 # 87 s
    good = {"codec": "hevc", "width": 1280, "height": 720, "duration": 87.02}
    assert cf.verify_output(good, "720p_h265", plan) == []
    assert any("codec" in p for p in cf.verify_output({**good, "codec": "h264"}, "720p_h265", plan))
    assert any("size" in p for p in cf.verify_output(good, "1080p_h265", plan))
    assert any("lasts" in p for p in cf.verify_output({**good, "duration": 60}, "720p_h265", plan))
    assert any("lasts" in p for p in cf.verify_output({k: v for k, v in good.items() if k != "duration"}, "720p_h265", plan))


# ------------------------------------------------------------------ the tools
def test_find_tools_prefers_the_flag_then_the_variable_then_path(monkeypatch, tmp_path):
    exe = ".exe" if sys.platform == "win32" else ""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for n in ("ffmpeg", "ffprobe"):
        (bindir / f"{n}{exe}").write_bytes(b"")
    mine = bindir / f"ffmpeg{exe}"
    monkeypatch.delenv("SAYGUARD_FFMPEG", raising=False)
    monkeypatch.setattr(cf.shutil, "which", lambda name: None)
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))
    with pytest.raises(cf.FootageError, match="ffmpeg not found"):
        cf.find_tools()
    assert cf.find_tools(str(mine)) == (mine, bindir / f"ffprobe{exe}")
    monkeypatch.setenv("SAYGUARD_FFMPEG", str(mine))
    assert cf.find_tools()[0] == mine
    with pytest.raises(cf.FootageError, match="--ffmpeg points to"):
        cf.find_tools(str(tmp_path / "gone"))
    monkeypatch.setenv("SAYGUARD_FFMPEG", str(tmp_path / "gone"))
    with pytest.raises(cf.FootageError, match="SAYGUARD_FFMPEG points to"):
        cf.find_tools()


def test_find_tools_needs_ffprobe_too(monkeypatch, tmp_path):
    lone = tmp_path / "ffmpeg"
    lone.write_bytes(b"")
    monkeypatch.setattr(cf.shutil, "which", lambda name: None)
    with pytest.raises(cf.FootageError, match="ffprobe not found"):
        cf.find_tools(str(lone))


class FakeFfmpeg:
    """Stands in for `run`: logs each command, can fail some, and 'makes' the output file a command names last."""

    def __init__(self, nvenc=(), fail=(), probes=None):
        self.calls, self.nvenc, self.fail, self.probes = [], set(nvenc), tuple(fail), probes or {}

    def __call__(self, cmd):
        cmd = list(cmd)
        self.calls.append(cmd)
        name = Path(cmd[0]).name
        if name.startswith("ffprobe"):
            info = self.probes.get(cmd[-1])
            if info is None:
                return SimpleNamespace(returncode=1, stdout="", stderr="no such file")
            return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(
                {"streams": [{"codec_name": info["codec"], "width": info["width"], "height": info["height"], "r_frame_rate": info.get("rate", "30/1")}],
                 "format": {"duration": str(info["duration"])}}))
        if "-f" in cmd and cmd[cmd.index("-f") + 1] == "lavfi":                   # the NVENC probe
            return SimpleNamespace(returncode=0 if cmd[cmd.index("-c:v") + 1] in self.nvenc else 1, stdout="", stderr="")
        if any(f in " ".join(cmd) for f in self.fail):
            return SimpleNamespace(returncode=1, stdout="", stderr="boom: it broke")
        out = Path(cmd[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"video")
        return SimpleNamespace(returncode=0, stdout="", stderr="")


@pytest.fixture
def ff(monkeypatch):
    fake = FakeFfmpeg()
    monkeypatch.setattr(cf, "run", fake)
    return fake


def test_auto_uses_nvenc_where_it_works_and_the_cpu_elsewhere(ff):
    ff.nvenc = {"h264_nvenc"}
    assert cf.choose_encoders(Path("ffmpeg"), "auto", ["h264", "h265"]) == {"h264": "h264_nvenc", "h265": "libx265"}
    assert cf.choose_encoders(Path("ffmpeg"), "cpu", ["h264", "h265"]) == {"h264": "libx264", "h265": "libx265"}
    ff.calls.clear()
    cf.choose_encoders(Path("ffmpeg"), "cpu", ["h264"])
    assert ff.calls == []                                                          # the CPU choice asks nothing
    with pytest.raises(cf.FootageError, match="cannot encode h265 with hevc_nvenc"):
        cf.choose_encoders(Path("ffmpeg"), "nvenc", ["h264", "h265"])
    ff.nvenc = {"h264_nvenc", "hevc_nvenc"}
    assert cf.choose_encoders(Path("ffmpeg"), "nvenc", ["h264", "h265"]) == {"h264": "h264_nvenc", "h265": "hevc_nvenc"}


def test_probe_reads_the_first_video_stream(ff, tmp_path):
    ff.probes[str(tmp_path / "v.mp4")] = {"codec": "h264", "width": 1920, "height": 1080, "rate": "30000/1001", "duration": 12.5}
    info = cf.probe(Path("ffprobe"), tmp_path / "v.mp4")
    assert info["codec"] == "h264" and info["duration"] == 12.5 and info["fps"] == pytest.approx(29.97, abs=0.01)
    with pytest.raises(cf.FootageError, match="cannot read"):
        cf.probe(Path("ffprobe"), tmp_path / "missing.mp4")


# ------------------------------------------------------------------ converting a clip
@pytest.fixture
def work(monkeypatch, tmp_path):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))
    src = tmp_path / "work" / "videos" / "raw" / "x.mp4"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"source")
    return SimpleNamespace(src=src, out=tmp_path / "out")


ENCODERS = {"h264": "libx264", "h265": "libx265"}
LOOP = {"min_loop_s": 60.0, "crossfade_s": 1.0, "fps": 25.0}


def prime(ff, work, duration=30.0, height=1080):
    """The source probes as `duration` s; every file the fake 'encodes' probes as what its name says."""
    ff.probes[str(work.src)] = {"codec": "h264", "width": 1920 if height == 1080 else 1280, "height": height, "duration": duration}


class Smart(FakeFfmpeg):
    """A fake that also gives each output the ffprobe answer a correct encode would have."""

    def __call__(self, cmd):
        r = super().__call__(cmd)
        cmd = list(cmd)
        if Path(cmd[0]).name.startswith("ffmpeg") and "-f" in cmd and cmd[cmd.index("-f") + 1] == "mp4" and r.returncode == 0:
            res, codec = Path(cmd[-1]).parent.name.split("_")
            w, h = cf.RESOLUTIONS[res]
            total = float(cmd[cmd.index("-t") + 1])
            info = {"codec": cf.PROBE_CODEC[codec], "width": w, "height": h, "duration": total + self.drift}
            self.probes[cmd[-1]] = dict(info)                                      # the .part file, and the name it is renamed to
            self.probes[cmd[-1].replace(".part.mp4", ".mp4")] = dict(info)
        return r

    drift = 0.0


@pytest.fixture
def smart(monkeypatch):
    fake = Smart()
    monkeypatch.setattr(cf, "run", fake)
    return fake


def convert(work, formats=cf.FORMATS, **kw):
    return cf.convert_clip(clip(), LOOP, formats, ENCODERS, work.out, Path("ffmpeg"), Path("ffprobe"), **kw)


def test_a_clip_becomes_four_verified_files(smart, work):
    prime(smart, work, 30.0)
    entries = convert(work)
    assert [e["format"] for e in entries] == list(cf.FORMATS) and {e["status"] for e in entries} == {"made"}
    for fmt in cf.FORMATS:
        assert (work.out / fmt / "hh01.mp4").is_file() and not (work.out / fmt / "hh01.part.mp4").exists()
    assert {e["duration_s"] for e in entries} == {87.0} and {e["repeats"] for e in entries} == {3}
    ffmpeg_calls = [c for c in smart.calls if Path(c[0]).name.startswith("ffmpeg")]
    assert len(ffmpeg_calls) == 5                                                  # one loop, four formats
    assert not (work.out / "_loops" / "hh01.mp4").exists()                         # the working copy is removed
    assert [e["encoder"] for e in entries] == ["libx264", "libx265", "libx264", "libx265"] and entries[0]["notes"] == []


def test_keep_loops_leaves_the_working_copy(smart, work):
    prime(smart, work)
    convert(work, ["720p_h264"], keep_loop=True)
    assert (work.out / "_loops" / "hh01.mp4").is_file()


def test_a_small_source_is_noted(smart, work):
    prime(smart, work, height=720)
    assert "scaled up" in convert(work, ["1080p_h264"])[0]["notes"][0]


def test_good_files_are_kept_and_force_makes_them_again(smart, work):
    prime(smart, work)
    convert(work, ["720p_h264"])
    smart.calls.clear()
    assert [e["status"] for e in convert(work, ["720p_h264"])] == ["kept"]
    assert not [c for c in smart.calls if Path(c[0]).name.startswith("ffmpeg")]
    assert [e["status"] for e in convert(work, ["720p_h264"], force=True)] == ["made"]


def test_a_file_of_the_wrong_length_is_made_again(smart, work):
    prime(smart, work)
    convert(work, ["720p_h264"])
    smart.probes[str(work.out / "720p_h264" / "hh01.mp4")]["duration"] = 10.0
    assert [e["status"] for e in convert(work, ["720p_h264"])] == ["made"]


def test_an_encode_that_comes_out_wrong_is_refused_and_not_kept(smart, work):
    prime(smart, work)
    smart.drift = 5.0
    with pytest.raises(cf.FootageError, match="lasts"):
        convert(work, ["720p_h264"])
    assert not (work.out / "720p_h264" / "hh01.mp4").exists() and not (work.out / "720p_h264" / "hh01.part.mp4").exists()
    assert not (work.out / "_loops" / "hh01.mp4").exists()


def test_an_ffmpeg_failure_says_what_was_being_made(monkeypatch, work):
    fake = Smart(fail=("libx265",))
    monkeypatch.setattr(cf, "run", fake)
    prime(fake, work)
    with pytest.raises(cf.FootageError, match=r"making 720p_h265/hh01.mp4 \(exit 1\): boom"):
        convert(work, ["720p_h264", "720p_h265"])
    assert (work.out / "720p_h264" / "hh01.mp4").is_file()                         # the one before it stays


def test_a_missing_source_is_an_error(smart, work):
    work.src.unlink()
    with pytest.raises(cf.FootageError, match="source file not found"):
        convert(work)


def test_main_burns_the_configs_caption_into_every_clip(monkeypatch, tmp_path, work):
    fake = Smart()
    monkeypatch.setattr(cf, "run", fake)
    monkeypatch.setattr(cf, "find_tools", lambda flag: (Path("ffmpeg"), Path("ffprobe")))
    prime(fake, work)
    cfg = tmp_path / "demo.yaml"
    cfg.write_text(yaml.safe_dump({**config(clip("a"), clip("b")), "caption": "Simulated scene"}), encoding="utf-8")
    assert cf.main(["--config", str(cfg), "--out", str(work.out), "--encoder", "cpu"]) == 0
    loops = [c for c in fake.calls if Path(c[0]).name.startswith("ffmpeg") and "-filter_complex" in c]
    assert len(loops) == 2 and all("text=Simulated scene" in c[c.index("-filter_complex") + 1] for c in loops)


def test_the_cut_comes_from_the_clip_settings(smart, work):
    prime(smart, work, 300.0)
    cf.convert_clip(clip(start_s=10, length_s=120, fps=30), LOOP, ["1080p_h264"], ENCODERS, work.out, Path("ffmpeg"), Path("ffprobe"))
    loop_cmd = next(c for c in smart.calls if Path(c[0]).name.startswith("ffmpeg"))
    assert "trim=start=11:end=130" in loop_cmd[loop_cmd.index("-filter_complex") + 1] and loop_cmd[loop_cmd.index("-r") + 1] == "30"


# ------------------------------------------------------------------ selecting clips, the manifest, main
def test_select_clips_takes_all_or_those_named_in_config_order():
    cfg = config(clip("a"), clip("b"), clip("c"))
    assert [c["id"] for c in cf.select_clips(cfg, None)] == ["a", "b", "c"]
    assert [c["id"] for c in cf.select_clips(cfg, ["c", "a"])] == ["a", "c"]
    with pytest.raises(cf.FootageError, match="not in the config: zz"):
        cf.select_clips(cfg, ["zz"])


def test_the_manifest_keeps_other_runs_and_replaces_the_same_clip_and_format(tmp_path):
    cf.write_manifest(tmp_path, {"fps": 25}, [{"id": "a", "format": "720p_h264", "encoder": "libx264"}, {"id": "b", "format": "720p_h264", "encoder": "libx264"}])
    cf.write_manifest(tmp_path, {"fps": 25}, [{"id": "a", "format": "720p_h264", "encoder": "h264_nvenc"}, {"id": "a", "format": "720p_h265", "encoder": "hevc_nvenc"}])
    files = json.loads((tmp_path / "convert_manifest.json").read_text(encoding="utf-8"))["files"]
    assert [(f["id"], f["format"], f["encoder"]) for f in files] == [
        ("a", "720p_h264", "h264_nvenc"), ("a", "720p_h265", "hevc_nvenc"), ("b", "720p_h264", "libx264")]
    (tmp_path / "convert_manifest.json").write_text("not json", encoding="utf-8")
    cf.write_manifest(tmp_path, {}, [{"id": "c", "format": "720p_h264"}])           # a damaged manifest does not stop a run
    assert len(json.loads((tmp_path / "convert_manifest.json").read_text(encoding="utf-8"))["files"]) == 1


def write_config(tmp_path, *clips, formats=None):
    path = tmp_path / "demo.yaml"
    path.write_text(yaml.safe_dump(config(*clips, formats=formats)), encoding="utf-8")
    return path


def test_main_list_needs_no_tools(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))
    assert cf.main(["--config", str(write_config(tmp_path, clip("a"), clip("b", extra_formats=["720p_h265"]))), "--list"]) == 0
    out = capsys.readouterr().out
    assert "a " in out and "b " in out and "no" in out and "Gate" in out and "720p_h264,720p_h265" in out


def test_main_makes_the_configs_formats_and_each_clips_extra_ones(monkeypatch, tmp_path, work, capsys):
    fake = Smart()
    fake.nvenc = {"h264_nvenc"}
    monkeypatch.setattr(cf, "run", fake)
    monkeypatch.setattr(cf, "find_tools", lambda flag: (Path("ffmpeg"), Path("ffprobe")))
    prime(fake, work)
    cfg = write_config(tmp_path, clip("a"), clip("b", extra_formats=["720p_h265"]))
    code = cf.main(["--config", str(cfg), "--out", str(work.out), "--min-loop", "20", "--crossfade", "2"])
    assert code == 0
    text = capsys.readouterr().out
    assert "h264 -> h264_nvenc" in text and "h265 -> libx265" in text
    manifest = json.loads((work.out / "convert_manifest.json").read_text(encoding="utf-8"))
    assert manifest["loop"]["min_loop_s"] == 20 and manifest["loop"]["crossfade_s"] == 2
    assert [(f["id"], f["format"], f["encoder"], f["duration_s"]) for f in manifest["files"]] == [
        ("a", "720p_h264", "h264_nvenc", 28.0), ("b", "720p_h264", "h264_nvenc", 28.0), ("b", "720p_h265", "libx265", 28.0)]
    assert (work.out / "720p_h264" / "a.mp4").is_file() and not (work.out / "720p_h265" / "a.mp4").exists()


def test_main_formats_option_replaces_the_config_for_every_clip(monkeypatch, tmp_path, work):
    fake = Smart()
    monkeypatch.setattr(cf, "run", fake)
    monkeypatch.setattr(cf, "find_tools", lambda flag: (Path("ffmpeg"), Path("ffprobe")))
    prime(fake, work)
    cfg = write_config(tmp_path, clip("a"), clip("b", extra_formats=["720p_h265"]))
    assert cf.main(["--config", str(cfg), "--out", str(work.out), "--formats", "1080p_h264", "--encoder", "cpu"]) == 0
    files = json.loads((work.out / "convert_manifest.json").read_text(encoding="utf-8"))["files"]
    assert [(f["id"], f["format"]) for f in files] == [("a", "1080p_h264"), ("b", "1080p_h264")]


def test_main_stops_with_a_message(monkeypatch, tmp_path, work, capsys):
    monkeypatch.setattr(cf, "find_tools", lambda flag: (_ for _ in ()).throw(cf.FootageError("ffmpeg not found: x")))
    ok = write_config(tmp_path, clip("a"))
    assert cf.main(["--config", str(ok)]) == 2 and "ffmpeg not found" in capsys.readouterr().err
    assert cf.main(["--config", str(ok), "--only", "zz"]) == 2
    assert cf.main(["--config", str(tmp_path / "gone.yaml")]) == 2
    monkeypatch.setattr(cf, "find_tools", lambda flag: (Path("ffmpeg"), Path("ffprobe")))      # past the tools: the options themselves
    capsys.readouterr()
    assert cf.main(["--config", str(ok), "--min-loop", "0"]) == 2
    assert "--min-loop must be above 0" in capsys.readouterr().err
    assert cf.main(["--config", str(ok), "--crossfade", "-1"]) == 2
    assert "--crossfade 0 or more" in capsys.readouterr().err


def test_the_config_dict_is_not_changed_by_a_run(monkeypatch, tmp_path, work):
    fake = Smart()
    monkeypatch.setattr(cf, "run", fake)
    monkeypatch.setattr(cf, "find_tools", lambda flag: (Path("ffmpeg"), Path("ffprobe")))
    prime(fake, work)
    cfg = write_config(tmp_path, clip("a"))
    before = copy.deepcopy(cf.load_config(cfg))
    cf.main(["--config", str(cfg), "--out", str(work.out), "--formats", "720p_h264", "--min-loop", "10"])
    assert cf.load_config(cfg) == before
