"""Turn the demo footage into the streams demo laptop 1 sends as "cameras".

Every clip of configs/demo_footage.yaml becomes one file per format it is made in: the config's `formats`
(720p H.264, what laptop 1 plays) plus the clip's own `extra_formats` (H.265 for the compatibility example),
as <out>/<resolution>_<codec>/<id>.mp4. The ids are cam01 ... cam08, the names laptop 1 reads from its
streams folder in name order (docs/DEMO_CHECKLIST.md): copy <out>/720p_h264/*.mp4 into it. Each file
- is a seamless loop: the last `crossfade_s` seconds of the cut are blended into its first ones, so when
  the player starts over there is no jump (a plain loop of a clip jumps; this one fades through it);
- is repeated until it is at least `min_loop_s` long, so a player that loops it does so rarely;
- has a constant frame rate, a key frame every 2 s with closed GOPs and no B-frames, like an IP camera
  stream, and no sound;
- is encoded with the graphics card (NVENC) when it works, else with libx264 / libx265.

    python scripts/convert_footage.py --list                       # the clips, their source files and checks
    python scripts/convert_footage.py [--only cam01 cam07] [--formats 720p_h264 720p_h265]
                                      [--encoder auto|nvenc|cpu] [--out DIR] [--force]

--formats replaces the config's choice for every clip. Needs ffmpeg and ffprobe (--ffmpeg, SAYGUARD_FFMPEG,
PATH, or <work dir>/tools/ffmpeg/bin). Footage never goes into git.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sayguard.config import resolve, work_dir  # noqa: E402

DEFAULT_CONFIG = ROOT / "configs" / "demo_footage.yaml"
RESOLUTIONS = {"1080p": (1920, 1080), "720p": (1280, 720)}
CODECS = ("h264", "h265")
FORMATS = tuple(f"{r}_{c}" for r in RESOLUTIONS for c in CODECS)
DEFAULT_FORMATS = ["720p_h264"]
MODES = ("hardhat", "warehouse")
USES = ("any", "demo-laptops-only")
RETAINED_TEST_SCENES = ("Warehouse_010", "Warehouse_013", "Warehouse_015", "Warehouse_018", "Warehouse_019", "Warehouse_022")
REQUIRED = ("id", "mode", "camera", "source", "source_url", "license", "license_url", "attribution", "use")
LOOP_DEFAULTS = {"min_loop_s": 60.0, "crossfade_s": 1.0, "fps": 25.0}
GOP_S = 2.0
CAPTION_HEIGHT = 0.04                # caption text height as a share of the frame height (about 14 px on a 640x360 sub-stream)
FONT_CANDIDATES = ("C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                   "/usr/share/fonts/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf")
MIN_PLAIN_S = 1.0                  # a cut must keep at least this much outside the crossfade
BITRATE_K = {("1080p", "h264"): 6000, ("1080p", "h265"): 3500, ("720p", "h264"): 3000, ("720p", "h265"): 1800}
CPU_ENCODER = {"h264": "libx264", "h265": "libx265"}
NVENC_ENCODER = {"h264": "h264_nvenc", "h265": "hevc_nvenc"}
PROBE_CODEC = {"h264": "h264", "h265": "hevc"}
ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class FootageError(RuntimeError):
    """A problem the user can fix (a bad config, a missing tool or source file)."""


# ------------------------------------------------------------------ the config
def check_config(data: object) -> list[str]:
    """Everything wrong with a parsed demo_footage.yaml, in words; empty when it is fine."""
    if not isinstance(data, dict) or not isinstance(data.get("clips"), list) or not data["clips"]:
        return ["the file needs a non-empty 'clips' list"]
    out: list[str] = []
    loop = data.get("loop") or {}
    for key in LOOP_DEFAULTS:
        v = loop.get(key, LOOP_DEFAULTS[key])
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or (key != "crossfade_s" and v == 0):
            out.append(f"loop.{key} must be a number above 0 (crossfade_s: 0 or more), not {v!r}")
    if not _formats_ok(data.get("formats", DEFAULT_FORMATS)) or not data.get("formats", DEFAULT_FORMATS):
        out.append(f"formats must be a non-empty list of {', '.join(FORMATS)}")
    if "caption" in data and not isinstance(data["caption"], str):
        out.append("caption must be text (or left out for none)")
    seen: set[str] = set()
    groups: dict[str, dict] = {}
    for n, clip in enumerate(data["clips"], 1):
        if not isinstance(clip, dict):
            out.append(f"clip #{n} is not a mapping")
            continue
        cid = str(clip.get("id", f"#{n}"))
        for key in REQUIRED:
            if not isinstance(clip.get(key), str) or not clip[key].strip():
                out.append(f"{cid}: '{key}' is missing or empty")
        if isinstance(clip.get("id"), str) and not ID_RE.match(clip["id"]):
            out.append(f"{cid}: id must be lower-case letters, digits and _, starting with a letter")
        if cid in seen:
            out.append(f"{cid}: id used twice")
        seen.add(cid)
        for key, allowed in (("mode", MODES), ("use", USES)):
            if isinstance(clip.get(key), str) and clip[key] not in allowed:
                out.append(f"{cid}: {key} must be one of {', '.join(allowed)}, not {clip[key]!r}")
        for key in ("source_url", "license_url"):
            if isinstance(clip.get(key), str) and clip[key].strip() and not clip[key].startswith("https://"):
                out.append(f"{cid}: {key} must be an https:// address")
        start, length, fps = clip.get("start_s", 0), clip.get("length_s"), clip.get("fps")
        if isinstance(start, bool) or not isinstance(start, (int, float)) or start < 0:
            out.append(f"{cid}: start_s must be 0 or more")
        if length is not None and (isinstance(length, bool) or not isinstance(length, (int, float)) or length <= 0):
            out.append(f"{cid}: length_s must be above 0 (or left out for the whole clip)")
        if fps is not None and (isinstance(fps, bool) or not isinstance(fps, (int, float)) or fps <= 0):
            out.append(f"{cid}: fps must be above 0")
        if isinstance(clip.get("source"), str) and any(s in clip["source"] for s in RETAINED_TEST_SCENES) and clip.get("use") != "demo-laptops-only":
            out.append(f"{cid}: a retained test scene may only be shown on the two demo laptops: set use: demo-laptops-only")
        if "extra_formats" in clip and not _formats_ok(clip["extra_formats"]):
            out.append(f"{cid}: extra_formats must be a list of {', '.join(FORMATS)}")
        group = clip.get("group")
        if group is not None:
            key = (start, length, fps)
            first = groups.setdefault(str(group), {"key": key, "id": cid})
            if first["key"] != key:
                out.append(f"{cid}: group {group} is played in sync with {first['id']}, so start_s, length_s and fps must match")
    return out


def _formats_ok(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(f, str) and f in FORMATS for f in value)


def load_config(path: str | Path = DEFAULT_CONFIG) -> dict:
    """The parsed config with the loop settings filled in; FootageError listing every problem otherwise."""
    p = Path(path)
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise FootageError(f"cannot read {p}: {e}") from e
    problems = check_config(data)
    if problems:
        raise FootageError(f"{p} has {len(problems)} problem(s):\n  " + "\n  ".join(problems))
    data["loop"] = {**LOOP_DEFAULTS, **(data.get("loop") or {})}
    data.setdefault("formats", list(DEFAULT_FORMATS))
    return data


# ------------------------------------------------------------------ planning one clip
@dataclass(frozen=True)
class LoopPlan:
    start_s: float
    end_s: float
    crossfade_s: float
    loop_s: float          # one seamless loop: the cut minus the crossfade
    repeats: int
    total_s: float         # what the finished file lasts
    fps: float


def plan_loop(source_s: float, start_s: float, length_s: float | None, crossfade_s: float, min_loop_s: float, fps: float) -> LoopPlan:
    """Where to cut and how often to repeat the seamless loop. Raises FootageError when the clip is too short."""
    end = source_s if length_s is None else start_s + length_s
    if end > source_s + 0.05:
        raise FootageError(f"the clip lasts {source_s:g} s but the cut ends at {end:g} s")
    cut = end - start_s
    if cut < 2 * crossfade_s + MIN_PLAIN_S:
        raise FootageError(f"the cut is {cut:g} s: too short for a {crossfade_s:g} s crossfade (needs 2 x crossfade + {MIN_PLAIN_S:g} s)")
    loop = cut - crossfade_s
    repeats = max(1, math.ceil(min_loop_s / loop - 1e-9))
    return LoopPlan(start_s, end, crossfade_s, loop, repeats, repeats * loop, fps)


def _t(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".") or "0"


def _esc(value: str) -> str:
    """A drawtext option value inside -filter_complex: escaped for the option, then for the graph."""
    value = re.sub(r"([\\':])", r"\\\1", value)
    return re.sub(r"([\\'\[\],;])", r"\\\1", value)


def find_font() -> str | None:
    """A font file drawtext can use; None lets ffmpeg pick its own."""
    return next((f for f in FONT_CANDIDATES if os.path.isfile(f)), None)


def caption_filter(text: str, height: int, font: str | None) -> str:
    """drawtext for the caption, top right on a dark box. Laptop 1's fake_cameras.py writes the camera name top left
    and its clock and frame number along the bottom, so the top right is the free corner."""
    size = max(12, round(height * CAPTION_HEIGHT))
    margin = max(4, size // 2)
    opts = ([f"fontfile={_esc(font)}"] if font else []) + [
        f"text={_esc(re.sub(r'([\\%])', r'\\\1', text))}", f"fontsize={size}", "fontcolor=white", "box=1", "boxcolor=black@0.6",
        f"boxborderw={max(2, size // 5)}", f"x=w-tw-{margin}", f"y={margin}"]
    return "drawtext=" + ":".join(opts)


def loop_graph(plan: LoopPlan, size: tuple[int, int], caption: str | None = None, font: str | None = None) -> str:
    """The filter graph that cuts the clip, crossfades its end into its beginning and fits it to `size`
    (shrunk to fit and padded with black: nothing is cropped away), with `caption` burned in when given."""
    w, h = size
    stages = [f"[0:v]fps={_t(plan.fps)}[v0]"]
    last = "v0"
    s, e, x = plan.start_s, plan.end_s, plan.crossfade_s
    if x > 0:
        stages += [
            f"[{last}]split[sa][sb]",
            # fps again after the cut: ffmpeg 7.0 hands xfade a stream without a frame rate otherwise
            # ("The inputs needs to be a constant frame rate; current rate of 1/0 is invalid")
            f"[sa]trim=start={_t(s + x)}:end={_t(e)},setpts=PTS-STARTPTS,fps={_t(plan.fps)}[a]",
            f"[sb]trim=start={_t(s)}:end={_t(s + x)},setpts=PTS-STARTPTS,fps={_t(plan.fps)}[b]",
            f"[a][b]xfade=transition=fade:duration={_t(x)}:offset={_t(e - s - 2 * x)}[x]",
        ]
        last = "x"
    else:
        stages.append(f"[{last}]trim=start={_t(s)}:end={_t(e)},setpts=PTS-STARTPTS[x]")
        last = "x"
    text = f",{caption_filter(caption, h, font)}" if caption else ""
    stages.append(f"[{last}]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1{text},format=yuv420p[out]")
    return ";".join(stages)


def loop_command(ffmpeg: Path, source: Path, graph: str, dest: Path, fps: float) -> list[str]:
    """Step 1: one seamless loop at 1080p, a near-lossless working copy the formats are made from."""
    return [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-filter_complex", graph, "-map", "[out]", "-an",
            "-r", _t(fps), "-c:v", "libx264", "-preset", "fast", "-crf", "12", "-pix_fmt", "yuv420p", str(dest)]


def encoder_args(resolution: str, codec: str, encoder: str, fps: float) -> list[str]:
    """Encoder options: a capped quality target, a closed GOP of GOP_S seconds, no B-frames."""
    kbps = BITRATE_K[(resolution, codec)]
    gop = str(max(1, round(fps * GOP_S)))
    cap = ["-maxrate", f"{kbps}k", "-bufsize", f"{2 * kbps}k"]
    if encoder == "libx264":
        return ["-c:v", "libx264", "-preset", "slow", "-crf", "21", *cap, "-profile:v", "high", "-bf", "0", "-g", gop, "-keyint_min", gop, "-sc_threshold", "0"]
    if encoder == "libx265":
        return ["-c:v", "libx265", "-preset", "medium", "-crf", "25", *cap, "-tag:v", "hvc1",
                "-x265-params", f"log-level=error:keyint={gop}:min-keyint={gop}:scenecut=0:open-gop=0:bframes=0"]
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "22", "-b:v", "0", *cap, "-profile:v", "high", "-bf", "0", "-g", gop, "-no-scenecut", "1", "-forced-idr", "1"]
    if encoder == "hevc_nvenc":
        return ["-c:v", "hevc_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "26", "-b:v", "0", *cap, "-tag:v", "hvc1", "-bf", "0", "-g", gop, "-no-scenecut", "1", "-forced-idr", "1"]
    raise FootageError(f"no encoder options for {encoder}")


def format_command(ffmpeg: Path, loop_file: Path, plan: LoopPlan, fmt: str, encoder: str, dest: Path) -> list[str]:
    """Step 2: one format, the loop repeated until the file is long enough."""
    resolution, codec = fmt.split("_")
    w, h = RESOLUTIONS[resolution]
    args = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y"]
    if plan.repeats > 1:
        args += ["-stream_loop", str(plan.repeats - 1)]
    args += ["-i", str(loop_file), "-t", _t(plan.total_s)]
    if resolution != "1080p":
        args += ["-vf", f"scale={w}:{h}:flags=lanczos"]
    args += ["-an", "-r", _t(plan.fps), *encoder_args(resolution, codec, encoder, plan.fps), "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-f", "mp4", str(dest)]
    return args


def verify_output(info: dict, fmt: str, plan: LoopPlan) -> list[str]:
    """What is wrong with an encoded file, from its ffprobe description ({'codec', 'width', 'height', 'duration'}); empty when fine."""
    resolution, codec = fmt.split("_")
    w, h = RESOLUTIONS[resolution]
    out = []
    if info.get("codec") != PROBE_CODEC[codec]:
        out.append(f"codec is {info.get('codec')}, expected {PROBE_CODEC[codec]}")
    if (info.get("width"), info.get("height")) != (w, h):
        out.append(f"size is {info.get('width')}x{info.get('height')}, expected {w}x{h}")
    dur = info.get("duration")
    if not isinstance(dur, (int, float)) or abs(dur - plan.total_s) > max(0.5, 2.0 / plan.fps):
        out.append(f"lasts {dur} s, expected {plan.total_s:g} s")
    return out


# ------------------------------------------------------------------ the tools
def find_tools(flag: str | None = None) -> tuple[Path, Path]:
    """(ffmpeg, ffprobe): --ffmpeg, then SAYGUARD_FFMPEG, then PATH, then <work dir>/tools/ffmpeg/bin.
    ffprobe is looked for next to ffmpeg first. A flag or variable naming a missing file is an error."""
    exe = ".exe" if os.name == "nt" else ""
    ffmpeg = None
    for origin, value in (("--ffmpeg", flag), ("SAYGUARD_FFMPEG", os.environ.get("SAYGUARD_FFMPEG"))):
        if value:
            if not Path(value).is_file():
                raise FootageError(f"{origin} points to {value}, which is not a file")
            ffmpeg = Path(value)
            break
    if ffmpeg is None:
        found = shutil.which("ffmpeg")
        local = work_dir() / "tools" / "ffmpeg" / "bin" / f"ffmpeg{exe}"
        ffmpeg = Path(found) if found else local if local.is_file() else None
    if ffmpeg is None:
        raise FootageError("ffmpeg not found: pass --ffmpeg, set SAYGUARD_FFMPEG, put it on PATH, or unpack it to "
                           f"{work_dir() / 'tools' / 'ffmpeg' / 'bin'}")
    beside = ffmpeg.with_name(f"ffprobe{exe}")
    found = str(beside) if beside.is_file() else shutil.which("ffprobe")
    if not found:
        raise FootageError(f"ffprobe not found next to {ffmpeg} or on PATH")
    return ffmpeg, Path(found)


def run(cmd: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(list(cmd), capture_output=True, text=True)


def nvenc_works(ffmpeg: Path, codec: str) -> bool:
    """Whether this PC can really encode `codec` with NVENC: a build that lists the encoder may still have no GPU for it."""
    r = run([str(ffmpeg), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=640x360:r=25:d=0.2",
             "-c:v", NVENC_ENCODER[codec], "-f", "null", "-"])
    return r.returncode == 0


def choose_encoders(ffmpeg: Path, preference: str, codecs: Sequence[str]) -> dict[str, str]:
    """{codec: encoder name}. auto: NVENC where it works; nvenc: NVENC or an error; cpu: libx264 / libx265."""
    if preference == "cpu":
        return {c: CPU_ENCODER[c] for c in codecs}
    out = {}
    for c in codecs:
        if nvenc_works(ffmpeg, c):
            out[c] = NVENC_ENCODER[c]
        elif preference == "nvenc":
            raise FootageError(f"--encoder nvenc: this PC cannot encode {c} with {NVENC_ENCODER[c]} (driver, GPU or ffmpeg build)")
        else:
            out[c] = CPU_ENCODER[c]
    return out


def probe(ffprobe: Path, path: Path) -> dict:
    """{'codec', 'width', 'height', 'fps', 'duration'} of the first video stream; FootageError when it cannot be read."""
    r = run([str(ffprobe), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,width,height,r_frame_rate",
             "-show_entries", "format=duration", "-of", "json", str(path)])
    try:
        data = json.loads(r.stdout)
        stream = data["streams"][0]
        num, _, den = str(stream.get("r_frame_rate", "0/1")).partition("/")
        return {"codec": stream.get("codec_name"), "width": stream.get("width"), "height": stream.get("height"),
                "fps": float(num) / float(den or 1) if float(den or 1) else 0.0, "duration": float(data["format"]["duration"])}
    except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError) as e:
        raise FootageError(f"cannot read {path} ({r.stderr.strip()[-200:] or e})") from e


# ------------------------------------------------------------------ converting
def run_checked(cmd: Sequence[str], what: str) -> None:
    r = run(cmd)
    if r.returncode != 0:
        raise FootageError(f"ffmpeg failed while making {what} (exit {r.returncode}): {r.stderr.strip()[-400:]}")


def convert_clip(clip: dict, loop: dict, formats: Sequence[str], encoders: dict[str, str], out_dir: Path,
                 ffmpeg: Path, ffprobe: Path, force: bool = False, keep_loop: bool = False, caption: str | None = None) -> list[dict]:
    """All the formats of one clip; one manifest entry per format. Files that are there and verify are kept unless `force`."""
    source = resolve(clip["source"])
    if not source.is_file():
        raise FootageError(f"{clip['id']}: source file not found: {source}")
    info = probe(ffprobe, source)
    fps = float(clip.get("fps") or loop["fps"])
    plan = plan_loop(info["duration"], float(clip.get("start_s", 0)), clip.get("length_s"), float(loop["crossfade_s"]), float(loop["min_loop_s"]), fps)
    notes = [f"source is {info['width']}x{info['height']}: the 1080p files are scaled up"] if (info.get("height") or 0) < 1080 else []
    entries, loop_file, loop_made = [], out_dir / "_loops" / f"{clip['id']}.mp4", False
    try:
        for fmt in formats:
            dest = out_dir / fmt / f"{clip['id']}.mp4"
            entry = {"id": clip["id"], "format": fmt, "file": f"{fmt}/{dest.name}", "encoder": encoders[fmt.split('_')[1]],
                     "loop_s": round(plan.loop_s, 3), "repeats": plan.repeats, "duration_s": round(plan.total_s, 3), "notes": notes}
            if dest.is_file() and not force:
                try:
                    if not verify_output(probe(ffprobe, dest), fmt, plan):
                        entries.append({**entry, "status": "kept", "bytes": dest.stat().st_size})
                        continue
                except FootageError:
                    pass
            if not loop_made:
                loop_file.parent.mkdir(parents=True, exist_ok=True)
                graph = loop_graph(plan, RESOLUTIONS["1080p"], caption, find_font() if caption else None)
                run_checked(loop_command(ffmpeg, source, graph, loop_file, fps), f"the loop of {clip['id']}")
                loop_made = True
            dest.parent.mkdir(parents=True, exist_ok=True)
            part = dest.with_name(f"{dest.stem}.part.mp4")
            run_checked(format_command(ffmpeg, loop_file, plan, fmt, entry["encoder"], part), f"{fmt}/{dest.name}")
            problems = verify_output(probe(ffprobe, part), fmt, plan)
            if problems:
                part.unlink(missing_ok=True)
                raise FootageError(f"{fmt}/{dest.name}: " + "; ".join(problems))
            part.replace(dest)
            entries.append({**entry, "status": "made", "bytes": dest.stat().st_size})
    finally:
        if not keep_loop:
            loop_file.unlink(missing_ok=True)
    return entries


def write_manifest(out_dir: Path, loop: dict, made: Sequence[dict]) -> None:
    """<out>/convert_manifest.json: what was made, with which encoder. Entries of an earlier run for other
    clips or formats stay; those for the same clip and format are replaced."""
    path = out_dir / "convert_manifest.json"
    try:
        old = json.loads(path.read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError, TypeError):
        old = []
    fresh = {(m["id"], m["format"]) for m in made}
    files = [m for m in old if isinstance(m, dict) and (m.get("id"), m.get("format")) not in fresh] + list(made)
    out_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"loop": loop, "files": sorted(files, key=lambda m: (m["id"], m["format"]))}, indent=2) + "\n", encoding="utf-8")


def select_clips(config: dict, only: Sequence[str] | None) -> list[dict]:
    """The clips to convert: all of them, or those `only` names (in config order)."""
    ids = {c["id"] for c in config["clips"]}
    unknown = [i for i in (only or []) if i not in ids]
    if unknown:
        raise FootageError("not in the config: " + ", ".join(unknown))
    return [c for c in config["clips"] if not only or c["id"] in only]


def clip_formats(config: dict, clip: dict, override: Sequence[str] | None = None) -> list[str]:
    """The formats one clip is made in: `override` (--formats) for every clip, else the config's `formats`
    and the clip's `extra_formats`, each once, in that order."""
    wanted = list(override) if override else [*config["formats"], *(clip.get("extra_formats") or [])]
    return list(dict.fromkeys(wanted))


def clip_table(config: dict) -> str:
    rows = ["id                 mode       use                 source present  formats                 camera"]
    for c in config["clips"]:
        fmts = ",".join(clip_formats(config, c))
        rows.append(f"{c['id']:18s} {c['mode']:10s} {c['use']:19s} {'yes' if resolve(c['source']).is_file() else 'no':14s}  {fmts:23s} {c['camera']}")
    return "\n".join(rows)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="default configs/demo_footage.yaml")
    p.add_argument("--out", type=Path, help="default <work dir>/footage/demo")
    p.add_argument("--only", nargs="+", metavar="ID", help="convert only these clips")
    p.add_argument("--formats", nargs="+", choices=FORMATS, help="for every clip (default: the config's formats plus each clip's extra_formats)")
    p.add_argument("--encoder", choices=("auto", "nvenc", "cpu"), default="auto", help="auto: the graphics card where it works")
    p.add_argument("--ffmpeg", help="path to ffmpeg (ffprobe is looked for next to it)")
    p.add_argument("--min-loop", type=float, help="shortest finished file in seconds (config: loop.min_loop_s)")
    p.add_argument("--crossfade", type=float, help="seconds blended across the loop point (config: loop.crossfade_s; 0 = none)")
    p.add_argument("--force", action="store_true", help="make files again even where a good one exists")
    p.add_argument("--keep-loops", action="store_true", help="keep the 1080p working loops under <out>/_loops")
    p.add_argument("--list", action="store_true", help="show the clips and whether their source files are there, then stop")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
        if args.list:
            print(clip_table(config))
            return 0
        loop = dict(config["loop"])
        if args.min_loop is not None:
            loop["min_loop_s"] = args.min_loop
        if args.crossfade is not None:
            loop["crossfade_s"] = args.crossfade
        if loop["min_loop_s"] <= 0 or loop["crossfade_s"] < 0:
            raise FootageError("--min-loop must be above 0 and --crossfade 0 or more")
        clips = select_clips(config, args.only)
        plans = [(clip, clip_formats(config, clip, args.formats)) for clip in clips]
        ffmpeg, ffprobe = find_tools(args.ffmpeg)
        codecs = sorted({f.split("_")[1] for _, fmts in plans for f in fmts})
        encoders = choose_encoders(ffmpeg, args.encoder, codecs)
        print("encoders:", ", ".join(f"{c} -> {e}" for c, e in encoders.items()))
        out_dir = args.out or work_dir() / "footage" / "demo"
        manifest: list[dict] = []
        for clip, fmts in plans:
            made = convert_clip(clip, loop, fmts, encoders, out_dir, ffmpeg, ffprobe, args.force, args.keep_loops, config.get("caption") or None)
            manifest += made
            print(f"{clip['id']:18s} " + "  ".join(f"{m['format']}:{m['status']}" for m in made))
        write_manifest(out_dir, loop, manifest)
        print(f"{len(manifest)} file(s) in {out_dir}; convert_manifest.json lists the encoder of each")
    except FootageError as e:
        print(f"convert_footage: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
