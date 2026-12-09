"""Can SayGuard's video path decode the cameras, and at what CPU cost?

Three jobs, all through the OpenCV that SayGuard itself uses:

    python scripts/check_codecs.py                      # build report: FFmpeg inside OpenCV, licence, decoders, RTSP transport
    python scripts/check_codecs.py --grab --out shots   # one PNG per fake camera (H.264 and H.265)
    python scripts/check_codecs.py --codec h265 --streams 8 --seconds 60   # decode load, markdown table

The licence check matters for the installer: opencv-python bundles its own FFmpeg, and
SayGuard may only ship an LGPL build (no GPL x264/x265).  The load measurement reads the
streams only through sayguard.sources.VideoSource, the class the pipeline uses, from a
fake_cameras instance in copy mode (no encoding on this PC, so the numbers are the reader's).
Usage and conclusions: docs/CAMERA_SIMULATOR.md.
"""
from __future__ import annotations

import argparse
import glob
import json
import logging
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
import fake_cameras as fc  # noqa: E402
from sayguard import sources  # noqa: E402
from sayguard.sources import VideoSource  # noqa: E402

GPL_MARKERS = (b"--enable-gpl", b"--enable-nonfree", b"libx264", b"libx265")
LICENSE_RE = re.compile(rb"(?:L?GPL version [0-9.]+(?: or later)?|nonfree and unredistributable)")
HWACCEL = {name: getattr(cv2, f"VIDEO_ACCELERATION_{name.upper()}", None)
           for name in ("none", "any", "d3d11", "vaapi", "mfx")}
HWACCEL_NAMES = {v: k for k, v in HWACCEL.items() if v is not None}


# ---------------------------------------------------------------------------
# Build and licence

def video_io_section(build_info: str) -> str:
    """The indented block under "Video I/O:" in cv2.getBuildInformation()."""
    lines = build_info.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "Video I/O:":
            indent = len(line) - len(line.lstrip())
            block = []
            for nxt in lines[i + 1:]:
                if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                    break
                block.append(nxt)
            return "\n".join(block)
    return ""


def buildinfo_gpl_hits(build_info: str) -> list[str]:
    """GPL encoders or flags mentioned in OpenCV's Video I/O section (LGPL does not count)."""
    sec = video_io_section(build_info)
    return [w for w in ("x264", "x265", "--enable-gpl") if w in sec] + (["GPL"] if re.search(r"\bGPL\b", sec) else [])


def bundled_ffmpeg_libs() -> list[Path]:
    """The FFmpeg libraries shipped inside the opencv-python wheel (Windows: one DLL)."""
    d = Path(cv2.__file__).resolve().parent
    pats = [d / "opencv_videoio_ffmpeg*.dll", d.parent / "opencv_*.libs" / "libav*",
            d / ".dylibs" / "libav*", d.parent / "opencv_*.libs" / "libswscale*"]
    found: list[Path] = []
    for pat in pats:
        found += [Path(p) for p in sorted(glob.glob(str(pat)))]
    return found


def scan_library(data: bytes) -> dict:
    """Licence evidence inside one FFmpeg library: the licence string FFmpeg compiles in
    (av*_license()) and the names a GPL build would contain."""
    markers = {m.decode(): data.count(m) for m in GPL_MARKERS}
    licenses = sorted({s.decode() for s in LICENSE_RE.findall(data)})
    return {"markers": markers, "licenses": licenses}


def license_verdict(scans: list[dict]) -> str:
    if not scans:
        return "unknown"
    if any(n for s in scans for n in s["markers"].values()):
        return "GPL"
    lic = {x for s in scans for x in s["licenses"]}
    if any(x.startswith("GPL") or x.startswith("nonfree") for x in lic):
        return "GPL"
    return "LGPL" if any(x.startswith("LGPL") for x in lic) else "unknown"


def license_report() -> dict:
    bi = cv2.getBuildInformation()
    ffmpeg_line = re.search(r"FFMPEG:\s*(.*)", bi)
    avcodec = re.search(r"avcodec:\s*YES \(([^)]+)\)", bi)
    libs = bundled_ffmpeg_libs()
    hits = buildinfo_gpl_hits(bi)
    scans = []
    for p in libs:
        s = scan_library(p.read_bytes())
        s["file"] = p.name
        scans.append(s)
    return {
        "opencv": cv2.__version__,
        "ffmpeg_backend": ffmpeg_line.group(1).strip() if ffmpeg_line else "not listed",
        "avcodec": avcodec.group(1) if avcodec else None,
        "buildinfo_gpl_hits": hits,
        "libraries": scans,
        "verdict": "GPL" if hits else license_verdict(scans),
    }


# ---------------------------------------------------------------------------
# Decoders (files made by the FFmpeg command line, decoded by OpenCV)

def decode_check(ffmpeg: Path | None, workdir: Path) -> dict[str, str]:
    out = {}
    for codec, encoders in (("h264", ("libx264", "libopenh264", "h264_mf")), ("h265", ("libx265", "hevc_mf"))):
        if ffmpeg is None:
            out[codec] = "skipped (no FFmpeg command line to make a sample)"
            continue
        try:
            have = fc.ffmpeg_encoders(ffmpeg)
        except fc.FakeCamError as e:          # e.g. --ffmpeg names a file that is no program
            out[codec] = f"skipped ({e})"
            continue
        enc = next((e for e in encoders if e in have), None)
        if enc is None:
            out[codec] = f"skipped (this FFmpeg has none of {', '.join(encoders)})"
            continue
        path = workdir / f"sample_{codec}.mkv"
        r = subprocess.run([str(ffmpeg), "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi",
                            "-i", "testsrc2=size=320x180:rate=10", "-t", "2", "-c:v", enc, "-pix_fmt", "yuv420p",
                            str(path)], **fc.no_window(capture_output=True, text=True, timeout=120))
        if r.returncode:
            out[codec] = f"skipped (encoding the sample failed: {r.stderr.strip()[-200:]})"
            continue
        cap = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
        n = 0
        while cap.isOpened():
            ok, _ = cap.read()
            if not ok:
                break
            n += 1
        cap.release()
        out[codec] = f"OK, {n}/20 frames decoded" if n >= 20 else f"FAILED, {n}/20 frames decoded"
    return out


def input_note(items: list[str] | None) -> str:
    """What the fake cameras of a measurement play: without --input they pick it themselves
    (fake_cameras.default_inputs, the same work dir), and synthetic frames decode differently."""
    if items:
        return ", ".join(items)
    found = fc.default_inputs()
    if found == ["testsrc"]:
        return "synthetic test pattern (no recordings in the work dir)"
    return f"{len(found)} recording(s) from the work dir"


def transport_note() -> str:
    opt = os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS")
    if opt is None:
        return "OPENCV_FFMPEG_CAPTURE_OPTIONS unset: OpenCV asks FFmpeg for RTSP over TCP"
    if re.search(r"rtsp_transport;tcp", opt):
        return f"OPENCV_FFMPEG_CAPTURE_OPTIONS={opt!r}: RTSP over TCP"
    return (f"WARNING: OPENCV_FFMPEG_CAPTURE_OPTIONS={opt!r} replaces OpenCV's default, so RTSP may use UDP; "
            "add rtsp_transport;tcp")


def report(args) -> int:
    rep = license_report()
    print(f"OpenCV {rep['opencv']}, FFmpeg backend: {rep['ffmpeg_backend']}, avcodec {rep['avcodec']}")
    print(f"Build information, Video I/O: GPL encoders/flags mentioned: {rep['buildinfo_gpl_hits'] or 'none'}")
    if not rep["libraries"]:
        print("Bundled FFmpeg library: not found next to cv2 (system OpenCV build?)")
    for s in rep["libraries"]:
        marks = ", ".join(f"{k} x{v}" for k, v in s["markers"].items())
        print(f"Bundled {s['file']}: licence string(s) {s['licenses'] or 'none found'}; {marks}")
    print(f"Licence verdict: {rep['verdict']}")
    try:
        ffmpeg = fc.find_tool("ffmpeg", args.ffmpeg)
        if args.ffmpeg:                       # named on purpose: one that cannot run is an error too
            fc.ffmpeg_encoders(ffmpeg)
    except fc.FakeCamError:
        if args.ffmpeg:                       # main() prints it, exit code 2
            raise
        ffmpeg = None
    with tempfile.TemporaryDirectory(prefix="sg_codecs_") as tmp:
        decodes = decode_check(ffmpeg, Path(tmp))
        for codec, res in decodes.items():
            print(f"Decode {codec.upper()} with OpenCV: {res}")
    unchecked = [c.upper() for c, res in decodes.items() if res.startswith("skipped")]
    if unchecked:
        print(f"NOT verified: decoding {' and '.join(unchecked)} (no sample could be made; see above)")
    api, params = sources._stream_open_args()
    apis = {getattr(cv2, n): n for n in ("CAP_FFMPEG", "CAP_ANY") if hasattr(cv2, n)}
    props = {getattr(cv2, n): n for n in dir(cv2) if n.startswith("CAP_PROP_") and "TIMEOUT" in n}
    shown = ", ".join(f"{props.get(k, k)}={v}" for k, v in zip(params[::2], params[1::2]))
    print(f"sayguard.sources opens network streams with {apis.get(api, api)} ({shown or 'no parameters'})")
    print(transport_note())
    print("Live check of transport and frames: --grab; decode load: --streams N --seconds S")
    if args.json:
        Path(args.json).write_text(json.dumps(rep, indent=1), encoding="utf-8")
    failed = any(res.startswith("FAILED") for res in decodes.values())     # a skipped sample is no failure
    return 0 if rep["verdict"] == "LGPL" and not failed else 1


# ---------------------------------------------------------------------------
# Fake cameras of our own

class TempCameras:
    """A fake_cameras instance on free ports for this check, shut down on exit."""

    def __init__(self, args, channels: int, codecs: tuple[str, ...], mode: str):
        self.args, self.channels, self.codecs, self.mode = args, channels, codecs, mode
        self.proc = None
        self.tmp = tempfile.TemporaryDirectory(prefix="sg_fakecams_", ignore_cleanup_errors=True)

    def __enter__(self) -> "TempCameras":
        a = self.args
        self.control_port = fc.free_port()
        port = fc.free_port()
        cmd = [sys.executable, str(HERE / "fake_cameras.py"), "--brand", "hikvision",
               "--channels", str(self.channels), "--codec", ",".join(self.codecs), "--mode", self.mode,
               "--no-main", "--tcp-only", "--listen", "127.0.0.1",   # read on this PC only
               "--port", str(port), "--control-port", str(self.control_port),
               "--status-file", str(Path(self.tmp.name) / "status.json"), "--run-dir", str(Path(self.tmp.name) / "run"),
               "--size", f"{a.size[0]}x{a.size[1]}", "--fps", str(a.fps)]
        for item in a.input or []:
            cmd += ["--input", item]
        for flag in ("ffmpeg", "mediamtx"):
            if getattr(a, flag):
                cmd += [f"--{flag}", getattr(a, flag)]
        self.log = open(Path(self.tmp.name) / "fake_cameras.log", "w", encoding="utf-8")
        try:     # Python calls __exit__ only after __enter__ returned: clean up here on any failure
            self.proc = fc._ChildJob().popen(cmd, stdout=self.log, stderr=subprocess.STDOUT,   # the log is UTF-8
                                             env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            print(f"Starting {self.channels} fake camera(s) ({','.join(self.codecs)}, {self.mode} mode) ...",
                  flush=True)
            end = time.monotonic() + (60 + (15 * self.channels if self.mode == "copy" else 0))
            status_file = Path(self.tmp.name) / "status.json"
            while time.monotonic() < end:
                if self.proc.poll() is not None:
                    raise fc.FakeCamError("fake_cameras exited:\n" + self._log_tail())
                # The child writes its status file only once it holds the control port.  Asked
                # before that, a connection to the free port could connect to itself and read
                # back its own request (a BadStatusLine seen once in the tests).
                if not status_file.exists():
                    time.sleep(0.2)
                    continue
                try:
                    st = self.status()
                    if all(c["sending"] for c in st["channels"]):
                        return self
                except fc.FakeCamError:
                    pass
                time.sleep(0.5)
            raise fc.FakeCamError("fake cameras did not start in time:\n" + self._log_tail())
        except BaseException:        # also Ctrl+C while waiting
            self.__exit__(None, None, None)
            raise

    def _log_tail(self) -> str:
        self.log.flush()
        try:
            text = (Path(self.tmp.name) / "fake_cameras.log").read_text(encoding="utf-8", errors="replace")
            return "\n".join(text.splitlines()[-12:])
        except OSError:
            return ""

    def status(self) -> dict:
        return fc.control_request(self.control_port, "GET", "/status", timeout=3)

    def __exit__(self, *exc) -> None:
        try:
            if self.proc and self.proc.poll() is None:
                try:
                    fc.control_request(self.control_port, "POST", "/shutdown", timeout=5)
                    self.proc.wait(20)
                except (fc.FakeCamError, subprocess.TimeoutExpired):
                    fc._kill(self.proc)
                except KeyboardInterrupt:        # a second Ctrl+C: do not wait any longer
                    fc._kill(self.proc)
                    raise
        finally:     # the temp folder holds the run's secrets (run/mediamtx.yml): always remove it
            self.log.close()
            for _ in range(30):      # a killed instance's processes may still hold files for a moment
                try:
                    shutil.rmtree(self.tmp.name)
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    time.sleep(0.1)
            self.tmp.cleanup()


def local_url(ch: dict, user: str = "", password: str = "", host: str | None = None) -> str:
    """The channel's sub-stream URL from this PC, with credentials.  host: the instance's
    --listen address when it accepts on that one only (status "listen"), else 127.0.0.1."""
    u = urllib.parse.urlsplit(ch["url_sub"])
    path = u.path + (f"?{u.query}" if u.query else "")
    if "password=***" in path:                          # XMEye: credentials live in the path
        path = path.replace("password=***", "password=" + urllib.parse.quote(password))
        auth = ""
    else:
        auth = f"{urllib.parse.quote(user, safe='')}:{urllib.parse.quote(password, safe='')}@" if user else ""
    host = host or "127.0.0.1"
    if ":" in host:                                      # an IPv6 address
        host = f"[{host}]"
    return f"rtsp://{auth}{host}:{u.port}{path}"


def mediamtx_list(control_port: int | None, what: str) -> list[dict]:
    """mediamtx's list of paths or RTSP sessions, asked through the fake cameras' control API
    (the mediamtx API itself needs a login only that instance knows)."""
    if not control_port:
        return []
    try:
        return fc.control_request(control_port, "GET", f"/mediamtx/{what}", timeout=3).get("items", [])
    except fc.FakeCamError:
        return []


def server_paths(control_port: int | None) -> dict:
    return {i["name"]: i for i in mediamtx_list(control_port, "paths")}


def reader_transports(control_port: int | None) -> dict[str, set[str]]:
    """path -> transports of the RTSP sessions reading it, as mediamtx sees them."""
    items = mediamtx_list(control_port, "rtspsessions")
    out: dict[str, set[str]] = {}
    for s in items:
        if s.get("state") == "read":
            out.setdefault(s.get("path", ""), set()).add(str(s.get("transport") or "?"))
    return out


# ---------------------------------------------------------------------------
# --grab

def wait_frames(srcs: list[VideoSource], timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if all(s.latest() is not None for s in srcs):
            return True
        time.sleep(0.1)
    return False


def save_png(path: Path, image) -> bool:
    """cv2.imwrite cannot open a path with non-ASCII characters on Windows (it then just returns
    False): encode in memory and let Python write the file."""
    ok, buf = cv2.imencode(".png", image)
    if not ok:
        print(f"could not encode {path.name}", file=sys.stderr)
        return False
    try:
        path.write_bytes(buf.tobytes())
        return True
    except OSError as e:
        print(f"could not save {path}: {e}", file=sys.stderr)
        return False


def contact_sheet(frames: list, cols: int = 4):
    """Frames in a grid (same size as the first frame each), for one screenshot of every channel."""
    h, w = frames[0].shape[:2]
    cols = min(cols, len(frames))
    rows = -(-len(frames) // cols)
    sheet = np.zeros((rows * h, cols * w, 3), np.uint8)
    for i, f in enumerate(frames):
        r, c = divmod(i, cols)
        sheet[r * h:(r + 1) * h, c * w:(c + 1) * w] = cv2.resize(f, (w, h)) if f.shape[:2] != (h, w) else f
    return sheet


def settled_status(control_port: int, timeout: float = 20.0, codecs=None) -> tuple[dict, list[str]]:
    """(status, channels still starting) once no channel is starting any more, or after
    timeout: right after `fake_cameras.py --start camN` the channel is 'starting' for a moment,
    and a grab then would skip it without a word.  codecs: only channels of these count."""
    end = time.monotonic() + timeout
    while True:
        st = fc.control_request(control_port, "GET", "/status", timeout=3)
        busy = [c["id"] for c in st["channels"] if c["state"] in ("starting", "restarting")
                and (not codecs or c["codec"] in codecs)]
        if not busy or time.monotonic() >= end:
            if busy:
                print(f"Still starting after {timeout:g} s, not grabbed: {', '.join(busy)}", file=sys.stderr)
            return st, busy
        time.sleep(0.5)


def grab(args) -> int:
    out = fc.ensure_dir(Path(args.out))
    temp = None
    missing: list[str] = []          # codecs asked for with --codec that no channel sends
    skipped: list[str] = []          # channels still starting when the grab began
    try:
        if args.url:
            targets = [{"id": f"url{i + 1}", "url": u, "codec": "?", "path": None} for i, u in enumerate(args.url)]
            control = None
        else:
            try:
                print(f"Asking the fake cameras on control port {args.control_port} ...", flush=True)
                st, skipped = settled_status(args.control_port, codecs=args.codec)
                user, password, control = args.user, args.password, args.control_port
                print(f"Using the running fake_cameras on control port {args.control_port}")
            except fc.FakeCamError:
                codecs = args.codec or ("h264", "h265")
                temp = TempCameras(args, len(codecs), codecs, "live").__enter__()   # cleans up itself if it fails
                st, user, password, control = temp.status(), "", "", temp.control_port
            if st.get("auth") and not user:
                print("The fake cameras ask for a login: pass --user and --password", file=sys.stderr)
            brand = fc.BRANDS[st["brand"]]
            targets = [{"id": c["id"], "url": local_url(c, user, password, st.get("listen")), "codec": c["codec"],
                        "path": brand.server_path(c["channel"], "sub")}
                       for c in st["channels"] if c["sending"]]
            missing = sorted(set(args.codec or ()) - {t["codec"] for t in targets})
            if missing and not temp:
                port = "" if args.control_port == fc.DEFAULT_CONTROL_PORT else f" --control-port {args.control_port}"
                cam = targets[0]["id"] if targets else st["channels"][0]["id"]      # one that sends
                print(f"The running fake cameras send no {', '.join(missing)} channel. Switch one, e.g.: "
                      f"python scripts/fake_cameras.py --start {cam} --codec {missing[0]}{port}", file=sys.stderr)
            if args.codec:
                targets = [t for t in targets if t["codec"] in args.codec]
        if not targets:
            print("No sending channel to grab from", file=sys.stderr)
            return 1
        srcs = [VideoSource(t["id"], t["url"]).start() for t in targets]
        t0 = time.monotonic()
        wait_frames(srcs, args.timeout)
        first = time.monotonic() - t0
        time.sleep(args.settle)   # past the next key frame: a reader that joins mid-GOP sees grey until then
        transports = reader_transports(control)
        paths = server_paths(control)
        rows, frames = [], []
        for t, s in zip(targets, srcs):
            pkt = s.latest()
            server_codec = ",".join(paths.get(t["path"], {}).get("tracks", [])) if t["path"] else ""
            if pkt is None:
                rows.append((t["id"], t["codec"], server_codec, "no frame", "-", "-"))
                continue
            h, w = pkt.frame.shape[:2]
            # --url: the codec is not known ("?", which Windows does not allow in a file name)
            name = out / (f"{t['id']}_{t['codec']}.png" if t["codec"] in fc.CODECS else f"{t['id']}.png")
            saved = save_png(name, pkt.frame)
            frames.append(pkt.frame)
            tr = ",".join(sorted(transports.get(t["path"], set()))) or "-"
            rows.append((t["id"], t["codec"], server_codec, f"{w}x{h}", tr, str(name) if saved else "not saved"))
        for s in srcs:
            s.stop()
        if len(frames) > 1 and save_png(out / "grid.png", contact_sheet(frames)):
            print(f"All frames side by side: {out / 'grid.png'}")
        print(f"\nFirst frames after {first:.1f} s; saved after {args.settle:g} s more.\n")
        print("| camera | codec (fake camera) | codec (mediamtx) | frame | RTSP transport | PNG |")
        print("|---|---|---|---|---|---|")
        for r in rows:
            print("| " + " | ".join(r) + " |")
        ok = all(r[3] != "no frame" and r[5] != "not saved" for r in rows)
        return 0 if ok and not missing and not skipped else 1
    finally:
        if temp:
            temp.__exit__(None, None, None)


# ---------------------------------------------------------------------------
# --streams: decode load

def pc_specs() -> dict:
    import psutil
    cpu = platform.processor()
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                cpu = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    elif os.path.exists("/proc/cpuinfo"):
        m = re.search(r"model name\s*:\s*(.*)", Path("/proc/cpuinfo").read_text(errors="replace"))
        cpu = m.group(1).strip() if m else cpu
    return {
        "cpu": cpu,
        "cores_physical": psutil.cpu_count(logical=False),
        "cores_logical": psutil.cpu_count(logical=True),
        "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
        "os": platform.platform(),
        "python": platform.python_version(),
        "opencv": cv2.__version__,
    }


class HwAccelPatch:
    """Ask OpenCV for hardware decoding in the streams VideoSource opens, without changing
    sayguard/sources.py: its open-parameter helper is wrapped for the duration of a run."""

    def __init__(self, accel: int | None):
        self.accel = accel
        self.orig = sources._stream_open_args

    def __enter__(self):
        if self.accel:
            orig = self.orig

            def patched():
                api, params = orig()
                return api, params + [cv2.CAP_PROP_HW_ACCELERATION, self.accel]
            sources._stream_open_args = patched
        return self

    def __exit__(self, *exc):
        sources._stream_open_args = self.orig


def hwaccel_in_use(url: str, accel: int | None) -> str:
    """Open one stream the way VideoSource would and ask OpenCV which acceleration it got."""
    with HwAccelPatch(accel):
        api, params = sources._stream_open_args()
    try:
        cap = cv2.VideoCapture(url, api, params)
    except cv2.error as e:
        return f"open failed ({e})"
    try:
        if not cap.isOpened():
            return "cannot open"
        got = int(cap.get(cv2.CAP_PROP_HW_ACCELERATION))
        name = HWACCEL_NAMES.get(got, str(got))
        end = time.monotonic() + 5     # a reader that joins mid-GOP may fail until the next key frame
        while time.monotonic() < end:
            if cap.read()[0]:
                return name
        return f"{name}, but no frame decoded in 5 s"
    finally:
        cap.release()


def summarize(n: int, seconds: float, cpu_s: float, logical: int, decoded: list[int], sent: list[int],
              outages: int) -> dict:
    tot_sent, tot_dec = sum(sent), sum(decoded)
    per_stream = [d / seconds for d in decoded]
    drops = [max(0, s - d) / s if s else 0.0 for s, d in zip(sent, decoded)]
    return {
        "streams": n,
        "seconds": round(seconds, 1),
        "cpu_one_core_pct": round(100 * cpu_s / seconds, 1),
        "cpu_all_cores_pct": round(100 * cpu_s / seconds / max(1, logical), 1),
        "fps_per_stream_mean": round(sum(per_stream) / n, 2) if n else 0.0,
        "fps_per_stream_min": round(min(per_stream), 2) if n else 0.0,
        "frames_sent": tot_sent,
        "frames_decoded": tot_dec,
        "dropped_pct": round(100 * max(0, tot_sent - tot_dec) / tot_sent, 2) if tot_sent else None,
        "worst_stream_dropped_pct": round(100 * max(drops), 2) if drops else None,
        "outages": outages,
    }


def _index(src: VideoSource) -> int:
    pkt = src.latest()
    return pkt.index if pkt else 0


def measure_once(n: int, hw: str, cams: TempCameras, args, logical: int) -> dict:
    import psutil
    st = cams.status()
    chans = st["channels"][:n]
    urls = [local_url(c, host=st.get("listen")) for c in chans]
    accel = HWACCEL.get(hw)
    proc = psutil.Process()
    with HwAccelPatch(accel if hw != "none" else None):
        srcs = [VideoSource(f"r{i + 1}", u).start() for i, u in enumerate(urls)]
        try:
            if not wait_frames(srcs, 30):     # measured anyway: such a stream counts as all frames dropped
                missing = [s.cam_id for s in srcs if s.latest() is None]
                print(f"  no frame from {', '.join(missing)} within 30 s", flush=True)
            time.sleep(args.warmup)
            sent0 = {c["id"]: c["frames_total"] for c in cams.status()["channels"]}
            idx0 = [_index(s) for s in srcs]
            c0, t0 = proc.cpu_times(), time.perf_counter()
            psutil.cpu_percent(None)
            offline: set[str] = set()
            while time.perf_counter() - t0 < args.seconds:
                time.sleep(0.5)
                offline |= {s.cam_id for s in srcs if not s.online}
            c1, t1 = proc.cpu_times(), time.perf_counter()
            idx1 = [_index(s) for s in srcs]
            system_cpu = psutil.cpu_percent(None)
            sent1 = {c["id"]: c["frames_total"] for c in cams.status()["channels"]}
            transports = reader_transports(cams.control_port)
        finally:
            for s in srcs:
                s.stop()
    row = summarize(n, t1 - t0, (c1.user - c0.user) + (c1.system - c0.system), logical,
                    [b - a for a, b in zip(idx0, idx1)], [sent1[c["id"]] - sent0[c["id"]] for c in chans],
                    len(offline))
    row["system_cpu_pct"] = round(system_cpu, 1)
    row["hwaccel_requested"] = hw
    row["hwaccel_in_use"] = hwaccel_in_use(urls[0], accel) if hw != "none" else "none"
    row["transport"] = ",".join(sorted(set().union(*transports.values()))) if transports else "?"
    end = time.monotonic() + 15          # let the readers disconnect before the next run
    while time.monotonic() < end and any(c["readers"] for c in cams.status()["channels"]):
        time.sleep(0.5)
    return row


def _cell(v) -> str:
    return "-" if v is None else f"{v:g}" if isinstance(v, float) else str(v)


def failed_row(n: int, hw: str, why: str) -> dict:
    """A row for a run whose reader process did not report (it crashed, or hung)."""
    keys = ("seconds", "cpu_one_core_pct", "cpu_all_cores_pct", "system_cpu_pct", "fps_per_stream_mean",
            "fps_per_stream_min", "frames_sent", "frames_decoded", "dropped_pct", "worst_stream_dropped_pct",
            "outages", "transport")
    return {"streams": n, **{k: None for k in keys}, "hwaccel_requested": hw, "hwaccel_in_use": why}


def markdown_table(rows: list[dict], codec: str, size: str, fps: int) -> str:
    head = ("| codec | streams | size@fps | seconds | reader CPU, % of one core | reader CPU, % of all cores "
            "| whole PC CPU % | decoded fps per stream (mean / min) | dropped frames % (all / worst stream) "
            "| outages | HW accel (asked / used) | RTSP transport |")
    lines = [head, "|" + "---|" * 12]
    for r in rows:
        c = {k: _cell(v) for k, v in r.items()}
        lines.append(
            f"| {codec.upper()} | {c['streams']} | {size}@{fps} | {c['seconds']} | {c['cpu_one_core_pct']} "
            f"| {c['cpu_all_cores_pct']} | {c['system_cpu_pct']} | {c['fps_per_stream_mean']} / "
            f"{c['fps_per_stream_min']} | {c['dropped_pct']} / {c['worst_stream_dropped_pct']} | {c['outages']} "
            f"| {c['hwaccel_requested']} / {c['hwaccel_in_use']} | {c['transport']} |")
    return "\n".join(lines)


class _RunningCameras:
    """The fake_cameras instance the parent process started, seen from a reader process."""

    def __init__(self, control_port: int):
        self.control_port = control_port

    def status(self) -> dict:
        return fc.control_request(self.control_port, "GET", "/status", timeout=3)


def measure_one(args) -> int:
    """Reader process for one row (hidden option --measure-one N): the hardware decoder can
    crash the whole process, which must not take the other rows with it."""
    import psutil
    row = measure_once(args.measure_one, args.hwaccel, _RunningCameras(args.control_port), args,
                       psutil.cpu_count(logical=True))
    Path(args.json).write_text(json.dumps(row), encoding="utf-8")
    return 0


def echo_err(text: str) -> None:
    """Print to stderr in whatever encoding it has (a file in cp950 cannot take every character);
    nothing when there is no stderr (pythonw.exe)."""
    err = sys.stderr
    if err is None or not text:
        return
    enc = getattr(err, "encoding", None) or "utf-8"
    err.write(text.encode(enc, "backslashreplace").decode(enc) + "\n")
    err.flush()


def measure_isolated(n: int, hw: str, cams: TempCameras, args) -> dict:
    """measure_once in a child process; a crash or a hang becomes a row that says so.  What the
    child prints (streams without a frame, decoder errors, a crash) goes to a file and is shown
    here on stderr afterwards, console or not.  A file, not a pipe: after a timeout only the
    child itself is waited for, not also any process that still holds the output open after the
    kill (one the reader started, or one stuck in a driver), which a pipe would wait for."""
    with tempfile.TemporaryDirectory(prefix="sg_row_", ignore_cleanup_errors=True) as tmp:
        out, log = Path(tmp) / "row.json", Path(tmp) / "reader.log"
        cmd = [sys.executable, str(Path(__file__).resolve()), "--measure-one", str(n), "--hwaccel", hw,
               "--control-port", str(cams.control_port), "--seconds", f"{args.seconds:g}",
               "--warmup", f"{args.warmup:g}", "--json", str(out)]
        with open(log, "wb") as said:
            try:
                rc = subprocess.run(cmd, **fc.no_window(stdout=said, stderr=subprocess.STDOUT,
                                                        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                                                        timeout=args.seconds + args.warmup + 120)).returncode
            except subprocess.TimeoutExpired:
                rc = "timeout"
        try:
            text = log.read_bytes().decode("utf-8", "backslashreplace").replace("\r\n", "\n").strip()
        except OSError:
            text = ""
        echo_err(text)
        if rc == 0 and out.is_file():
            return json.loads(out.read_text(encoding="utf-8"))
    if rc == "timeout":
        why = "reader process hung"
    elif rc < 0:                         # POSIX: killed by a signal
        why = f"reader process crashed (signal {-rc})"
    elif rc > 255:                       # Windows: an NTSTATUS such as 0xc0000005, access violation
        why = f"reader process crashed (exit code {rc:#010x})"
    else:
        why = f"reader process failed (exit code {rc})"
    end = time.monotonic() + 15          # its connections close with it
    while time.monotonic() < end and any(c["readers"] for c in cams.status()["channels"]):
        time.sleep(0.5)
    return failed_row(n, hw, why)


def measure(args) -> int:
    try:
        import psutil  # noqa: F401
    except ImportError:
        print("the load measurement needs psutil (pip install psutil)", file=sys.stderr)
        return 2
    counts = args.streams
    hws = [h.strip().lower() for h in args.hwaccel.split(",") if h.strip()]
    bad = [h for h in hws if h not in HWACCEL or (h != "none" and HWACCEL[h] is None)]
    if not hws or bad:
        print(f"bad --hwaccel ({', '.join(bad)}); choices: "
              f"{', '.join(k for k, v in HWACCEL.items() if v is not None)}", file=sys.stderr)
        return 2
    codec = (args.codec or ("h265",))[0]
    specs = pc_specs()
    size = f"{args.size[0]}x{args.size[1]}"
    rows = []

    def save():                          # after every row: a later failure keeps what was measured
        if args.json:
            Path(args.json).write_text(json.dumps({"pc": specs, "codec": codec, "size": size, "fps": args.fps,
                                                   "mode": args.mode, "input": input_note(args.input),
                                                   "rows": rows}, indent=1), encoding="utf-8")

    with TempCameras(args, max(counts), (codec,), args.mode) as cams:
        for hw in hws:
            for n in counts:
                print(f"Reading {n} {codec.upper()} stream(s) for {args.seconds:g} s, hwaccel {hw} ...", flush=True)
                rows.append(measure_isolated(n, hw, cams, args))
                print("  " + markdown_table(rows[-1:], codec, size, args.fps).splitlines()[-1], flush=True)
                save()
    print()
    print(f"PC: {specs['cpu']}, {specs['cores_physical']} cores / {specs['cores_logical']} threads, "
          f"{specs['ram_gb']} GB RAM, {specs['os']}, Python {specs['python']}, OpenCV {specs['opencv']}")
    print(f"Streams: fake_cameras {args.mode} mode, {codec.upper()} {size}@{args.fps}, "
          f"input {input_note(args.input)}; readers: sayguard.sources.VideoSource; {transport_note()}")
    print()
    print(markdown_table(rows, codec, size, args.fps))
    return 0


# ---------------------------------------------------------------------------
# Option values: a bad number is an argparse error, not a traceback later on

def stream_counts(text: str) -> list[int]:
    """--streams: 8, or a list such as 4,8,12,16 (fake_cameras serves at most 64)."""
    try:
        counts = sorted({int(x) for x in text.split(",") if x.strip()})
    except ValueError:
        counts = []
    if not counts or counts[0] < 1 or counts[-1] > 64:
        raise argparse.ArgumentTypeError(f"give a number of streams 1..64, or a list such as 4,8,12,16, not {text!r}")
    return counts


MAX_SECONDS = 86400.0     # one day: time.sleep() overflowed on --settle 1e10 (a traceback)


def _seconds(text: str, zero_ok: bool) -> float:
    try:
        v = float(text)
    except ValueError:
        v = math.nan
    if not (math.isfinite(v) and (v >= 0 if zero_ok else v > 0) and v <= MAX_SECONDS):
        raise argparse.ArgumentTypeError(f"must be a number of seconds {'0' if zero_ok else 'above 0'} to "
                                         f"{MAX_SECONDS:g}, not {text!r}")
    return v


def above_zero(text: str) -> float:
    return _seconds(text, zero_ok=False)


def zero_or_more(text: str) -> float:
    return _seconds(text, zero_ok=True)


def _whole(text: str, low: int, high: int) -> int:
    if not (re.fullmatch(r"\s*[0-9]+\s*", text) and low <= int(text) <= high):
        raise argparse.ArgumentTypeError(f"must be a whole number {low}..{high}, not {text!r}")
    return int(text)


def port_number(text: str) -> int:
    return _whole(text, 1, 65535)


def frame_rate(text: str) -> int:
    return _whole(text, 1, 120)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="OpenCV/FFmpeg decode checks for SayGuard. See docs/CAMERA_SIMULATOR.md.")
    p.add_argument("--grab", action="store_true", help="save one frame per fake camera as PNG")
    p.add_argument("--streams", type=stream_counts, default=None,
                   help="measure decode load with N streams, 1..64 (or a list: 4,8,12,16)")
    p.add_argument("--codec", type=fc.parse_codecs, default=None,
                   help="--grab: only channels of these codecs (default: every sending channel; the two cameras "
                        "it starts itself are h264,h265); --streams: codec to measure (default h265)")
    p.add_argument("--seconds", type=above_zero, default=60.0, help="measurement window per row (default 60)")
    p.add_argument("--warmup", type=zero_or_more, default=5.0, help="seconds of reading before the window starts")
    p.add_argument("--hwaccel", default="none", help="none, any, d3d11, vaapi, mfx, or a list: none,any")
    p.add_argument("--mode", choices=("copy", "live"), default="copy",
                   help="--streams: copy (default, no encoding on this PC) or live")
    p.add_argument("--size", type=fc.parse_size, default=(640, 360), help="stream size (default 640x360)")
    p.add_argument("--fps", type=frame_rate, default=15, help="frames per second, 1..120 (default 15)")
    p.add_argument("--input", action="append", help="fake camera input (see fake_cameras.py --input)")
    p.add_argument("--url", action="append", help="--grab: read this RTSP URL instead of fake cameras")
    p.add_argument("--out", default=str(fc.work_dir() / "b2_evidence"), help="--grab: folder for the PNGs")
    p.add_argument("--settle", type=zero_or_more, default=3.0, help="--grab: seconds to read before saving a frame")
    p.add_argument("--timeout", type=above_zero, default=20.0, help="--grab: seconds to wait for the first frame")
    p.add_argument("--control-port", type=port_number, default=fc.DEFAULT_CONTROL_PORT,
                   help="--grab: control port of a running fake_cameras")
    p.add_argument("--user", default="", help="--grab: login for a running fake_cameras")
    p.add_argument("--password", default="")
    p.add_argument("--json", default=None, help="also write the results to this JSON file")
    p.add_argument("--ffmpeg", default=None)
    p.add_argument("--mediamtx", default=None)
    p.add_argument("--measure-one", type=int, default=None, help=argparse.SUPPRESS)   # reader process of one row
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    try:
        # options that used to be ignored without a word
        if args.streams and args.codec and len(set(args.codec)) > 1:
            raise fc.FakeCamError(f"--streams measures one codec, not {','.join(args.codec)}: "
                                  "give --codec h264 or h265 (one run each)")
        if args.grab and args.json:
            raise fc.FakeCamError("--json saves the report or the --streams rows; --grab saves PNGs only")
        if args.measure_one:
            return measure_one(args)
        if args.streams:
            return measure(args)
        if args.grab:
            return grab(args)
        return report(args)
    except fc.FakeCamError as e:
        print(f"check_codecs: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
