"""SayGuard knowledge for the compute-placement monitor: the models, where each one runs, what each one costs.

Costs are public figures, all as FLOPs = 2 x multiply-adds (the convention of Ultralytics' GFLOPs and of Hailo's "OPS"):
- YOLOv8s at 640x640: 28.6 GFLOPs per frame (Ultralytics YOLOv8 docs; Hailo Model Zoo v5.4.0, Hailo-10H yolov8s,
  OPS 28.6 G; SayGuard's own 2-class model: docs/results/detector_metrics.json, 28.6 GFLOPs).
- CLIP ViT-B/32 image encoder at 224x224: 8.8 GFLOPs per crop (Hailo Model Zoo v5.4.0 clip_vit_b_32_image_encoder,
  OPS 8.8 G; open_clip model_profile.csv, 8.82).
- Whisper-Small: ESTIMATE from the public architecture (openai/whisper-small config.json): about 96 GFLOPs per 10 s
  encoder window (Hailo's build turns audio into 10 s windows: hailo_model_zoo_genai v5.3.0 MODELS.rst) plus about
  14 GFLOPs of cross-attention keys and values, and about 0.3 GFLOPs per output token.
- Qwen2.5-1.5B-Instruct: ESTIMATE, 2 x 1.54 B parameters = about 3.1 GFLOPs per token, prompt and answer alike.
- UGen300-USB-8G (ASUS tech spec): Hailo-10H, 40 TOPS INT4 / 20 TOPS INT8, 8 GB LPDDR4, USB 3.1 Gen2, 2.5 W typical.

Nothing here is measured on the chip.  Numbers that are (in /api/state: stats.*, cameras.*.fps, hailo.*, *.avg_ms,
open_vocab.ms) go into the snapshot only with --internal: measured chip numbers are not published.  The configured frame
rate (streams.fps) is left out too unless --show-rate or --internal, because SayGuard's own dashboard hides it.
"""
from __future__ import annotations

import collections
import os
import re
import time
from pathlib import Path

WORK = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "SayGuard"

# ------------------------------------------------------------------------------------------- public figures
YOLO_GFLOP = 28.6          # per 640x640 frame
CLIP_GFLOP = 8.8           # per 224x224 crop
WHISPER_WIN_GFLOP = 110.0  # per 10 s window: encoder ~96 + cross-attention K/V ~14 (estimate)
WHISPER_TOK_GFLOP = 0.3    # per output token (estimate)
# SenseVoice-Small (FunAudioLLM; asr.backend: hailo_sensevoice): only its encoder runs on the chip, 50 SAN-M layers,
# 221.3 M parameters (DFC), a fixed 171 rows = one 10 s window. ESTIMATE 2 x 221.3 M x 171 = 75.7 GFLOP, plus about 3 for
# attention. Non-autoregressive CTC: no per-token cost on the chip. The host does fbank, LFR, CMVN (~0.1 GFLOP) and the
# CTC output layer (171 x 512 x 25055 x 2 = 4.4 GFLOP, numpy).
SENSEVOICE_WIN_GFLOP = 79.0
SENSEVOICE_HOST_GFLOP = 4.4
SENSEVOICE_DIR = "@work/models/sensevoice"           # asr.sensevoice_dir's default
SENSEVOICE_HEF = "SenseVoiceSmall_encoder.hef"


def is_sensevoice(asr_state: dict | None, facts: dict | None) -> bool:
    """SayGuard's speech model is SenseVoice: its status says so (asr.backend), or before it loads, its config."""
    b = str((asr_state or {}).get("backend") or "")
    if not b:
        b = str(((facts or {}).get("backend") or {}).get("asr") or "")
    return "sensevoice" in b.lower()
QWEN_TOK_GFLOP = 3.1       # per token (estimate, 2 x 1.54 B)
RULE_PROMPT_TOK, RULE_ANSWER_TOK = 600, 80      # rough size of one spoken-rule request (estimate; answer capped at 300)
SPEECH_S, SPEECH_TOK = 5, 25                    # a typical spoken rule: about 5 s, about 25 words-pieces
UGEN_RAM_MB = 8 * 1024

CHIP_SPEC = {
    "en": "ASUS UGen300 (USB) · Hailo-10H · 40 TOPS INT4 / 20 TOPS INT8 · 8 GB LPDDR4 of its own · 2.5 W typical (vendor spec)",
    "zh": "ASUS UGen300（USB）· Hailo-10H · 40 TOPS INT4／20 TOPS INT8 · 自帶 8 GB LPDDR4 · 典型 2.5 W（原廠規格）",
}

# AI runtimes that would mean a model runs on the laptop's CPU or GPU (module base names, lower case, substrings)
HOST_AI_RUNTIMES = [
    ("PyTorch", ["torch_cpu", "torch_python", "torch_cuda", "c10.dll"]),
    ("ONNX Runtime", ["onnxruntime"]),
    ("CUDA", ["cudart", "cublas", "cudnn", "nvcuda.dll"]),
    ("OpenVINO", ["openvino"]),
    ("DirectML", ["directml"]),
    ("TensorFlow", ["tensorflow"]),
    ("CTranslate2", ["ctranslate2"]),
    ("llama.cpp", ["ggml", "llama.dll"]),
]
CHIP_RUNTIME = ["hailort", "_pyhailort"]      # HailoRT: the UGen300's runtime library

AI_KEYS = ("detect", "verify", "asr", "llm")
CHIP_USER = {"detect": "detector", "verify": "verifier", "asr": "asr", "llm": "llm"}
MODEL_CFG = {"detect": "detector", "verify": "verifier", "asr": "asr", "llm": "llm"}
STATE_SECT = {"verify": "verifier", "asr": "asr", "llm": "llm", "openvocab": "open_vocab"}
MODEL_DEFAULT = {
    "detect": "models/helmet_yolov8s.hef",
    "verify": "models/clip_vit_b_32.hef",
    "asr": "models/genai/Whisper-Small.hef",
    "llm": "models/genai/Qwen2.5-1.5B-Instruct.hef",
}

# SayGuard's status codes (sayguard/codes.py), as the page says them
STATUS_TEXT = {
    "unplugged": ("UGen300 not connected", "UGen300 未連接"),
    "busy": ("chip held by another program", "晶片被別的程式佔用"),
    "fault": ("chip stopped answering, reopening", "晶片沒有回應，正在重開"),
    "no_model": ("model file missing", "找不到模型檔"),
    "no_driver": ("UGen300 driver not running", "UGen300 驅動程式沒有執行"),
    "no_runtime": ("runtime not installed", "沒有安裝執行環境"),
    "unreachable": ("model server does not answer", "模型伺服器沒有回應"),
    "loading": ("loading", "載入中"),
    "error": ("error", "錯誤"),
}


def _bi(en: str, zh: str) -> dict:
    return {"en": en, "zh": zh}


def _status(code: str) -> dict:
    en, zh = STATUS_TEXT.get(code, (code, code))
    return _bi(en, zh)


# ------------------------------------------------------------------------------------------- SayGuard's config file
def config_path_from_cmdline(cmdline: list[str]) -> Path | None:
    for i, a in enumerate(cmdline):
        if a == "--config" and i + 1 < len(cmdline):
            return Path(cmdline[i + 1])
        if a.startswith("--config="):
            return Path(a.split("=", 1)[1])
    return None


def service_config_path(service: str = "sayguard") -> Path | None:
    """The config the SayGuard service runs, read without administrator rights: the service's program path is in the
    registry (readable by every user), and WinSW reads its arguments from the .xml next to that program."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Services\{service}") as k:
            image = str(winreg.QueryValueEx(k, "ImagePath")[0])
    except Exception:
        return None
    m = re.match(r'\s*"([^"]+)"|\s*(\S+)', image)
    exe = Path(m.group(1) or m.group(2)) if m else None
    if exe is None:
        return None
    try:
        text = exe.with_suffix(".xml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    args = re.search(r"<arguments>(.*?)</arguments>", text, re.S)
    if not args:
        return None
    c = re.search(r'--config(?:\s+|=)(?:"([^"]+)"|(\S+))', args.group(1))
    if not c:
        return None
    return Path((c.group(1) or c.group(2)).replace("%BASE%", str(exe.parent)))


def read_config(config_path: Path | None) -> dict:
    if config_path is None:
        return {}
    try:
        import yaml
        return yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def model_files(config_path: Path | None = None, cfg: dict | None = None) -> dict:
    """key -> {"path", "name", "mb"} for each model file SayGuard's config names (file size: what is sent to the UGen300)."""
    cfg = read_config(config_path) if cfg is None else cfg
    rel = dict(MODEL_DEFAULT)
    for key, sect in MODEL_CFG.items():
        hef = (cfg.get(sect) or {}).get("hef") if isinstance(cfg.get(sect), dict) else None
        if isinstance(hef, str) and hef:
            rel[key] = hef
    a = cfg.get("asr") if isinstance(cfg.get("asr"), dict) else {}
    if "sensevoice" in str(a.get("backend") or "").lower():          # SenseVoice: a folder, the encoder HEF in it
        rel["asr"] = str(a.get("sensevoice_dir") or SENSEVOICE_DIR).rstrip("/\\") + "/" + SENSEVOICE_HEF
    out = {}
    for key, p in rel.items():
        p = p.replace("\\", "/")
        path = WORK / p[len("@work/"):] if p.startswith("@work/") else (Path(p) if os.path.isabs(p) else WORK / p)
        try:
            mb = path.stat().st_size / 2**20
        except OSError:
            mb = None
        out[key] = {"path": str(path), "name": path.name, "mb": mb}
    return out


def config_facts(config_path: Path | None = None, cfg: dict | None = None) -> dict:
    """What SayGuard's config says, without any address, password or frame rate: each model's configured backend
    (where it runs before its status says so), which optional models are on, how many cameras of each kind."""
    cfg = read_config(config_path) if cfg is None else cfg
    if not cfg:
        return {}
    sect = lambda name: cfg.get(name) if isinstance(cfg.get(name), dict) else {}   # noqa: E731
    backend = {k: str(sect(s).get("backend") or "") for k, s in MODEL_CFG.items()}
    ov = sect("open_vocab")
    backend["openvocab"] = str(ov.get("backend") or ov.get("device") or ov.get("weights") or "")
    enabled = {"verify": sect("verifier").get("enabled", True) is not False,
               "openvocab": ov.get("enabled", True) is not False}      # SayGuard's default is on
    cams = [c for c in (cfg.get("cameras") or []) if isinstance(c, dict)]
    rtsp = sum(1 for c in cams if c.get("ip") or str(c.get("source") or "").lower().startswith(("rtsp:", "rtsps:")))
    files = sum(1 for c in cams if not c.get("ip") and c.get("source")
                and not str(c.get("source")).lower().startswith(("rtsp:", "rtsps:", "http:", "https:")))
    return {"backend": backend, "enabled": enabled,
            "sources": {"n": len(cams), "rtsp": rtsp, "file": files} if cams else {}}


# ------------------------------------------------------------------------------------------- activity
class ActivityTracker:
    """Turns momentary signals into a steady "running" light (held a few seconds so short jobs stay visible),
    and keeps short running means so a light does not blink with Windows' 15.6 ms CPU-time steps."""

    def __init__(self):
        self.until: dict[str, float] = {}
        self.prev: dict[str, int] = {}
        self.hist: dict[str, collections.deque] = {}

    def bump(self, key: str, hold: float = 4.0):
        self.until[key] = max(self.until.get(key, 0.0), time.monotonic() + hold)

    def counter(self, key: str, value) -> None:
        """A counter that went up means the work ran since the last look."""
        if value is None:
            return
        old = self.prev.get(key)
        if old is not None and value > old:
            self.bump(key)
        self.prev[key] = value

    def on(self, key: str) -> bool:
        return time.monotonic() < self.until.get(key, 0.0)

    def latch(self, key: str, on: bool, off: bool) -> bool:
        """A light with hysteresis: turns on when `on`, off when `off`, otherwise keeps its last value."""
        cur = self.prev.get("latch:" + key, False)
        cur = True if on else (False if off else cur)
        self.prev["latch:" + key] = cur
        return bool(cur)

    def avg(self, key: str, value, n: int = 8) -> float | None:
        """Mean of the last n values (about n seconds)."""
        d = self.hist.setdefault(key, collections.deque(maxlen=n))
        if value is not None:
            d.append(float(value))
        return sum(d) / len(d) if d else None


# ------------------------------------------------------------------------------------------- helpers
def _where_of(text: str) -> str | None:
    t = text.lower()
    if "hailo" in t or "ugen" in t:
        return "ugen"
    if any(k in t for k in ("cuda", "gpu", "directml")):
        return "gpu"
    if "ollama" in t:                 # Ollama on a PC and hailo-ollama answer the same: cannot tell
        return None
    if any(k in t for k in ("cpu", "onnx", "torch", "openvino", "ultralytics", ".pt")):
        return "cpu"
    return None


def _where(kind: str, state: dict, backends: dict) -> str:
    """Where a model runs: from SayGuard's own status, else from its config, else "unknown" (never assumed)."""
    if state:
        if kind == "detect":
            text = str(state.get("detector") or "")
        else:
            sect = state.get(STATE_SECT[kind]) or {}
            text = " ".join(str(sect.get(k) or "") for k in ("device", "backend")) if isinstance(sect, dict) else ""
        w = _where_of(text)
        if w:
            return w
    return _where_of(str(backends.get(kind) or "")) or "unknown"


def _err(sect: dict | None) -> str | None:
    if not sect:
        return None
    code = str(sect.get("code") or "")
    if sect.get("state") == "error" or (sect.get("ok") is False and code not in ("idle", "loading", "disabled", "")):
        return code or "error"
    return None


CPU_TURBO_MHZ = {"i5-10500H": 4500}     # Intel spec, max turbo; Windows reports only the base clock


def cpu_turbo_mhz(machine: dict) -> int | None:
    m = re.search(r"\b(i[3579]-\d{4,5}[A-Z]*)", str(machine.get("cpu") or ""))
    return CPU_TURBO_MHZ.get(m.group(1)) if m else None


def cpu_peak_gflops(machine: dict) -> float | None:
    """Theoretical FP32 peak of the laptop CPU at base clock: cores x GHz x 32 (AVX2: two 8-wide FMA units per core).
    Only for Intel Core CPUs, where that holds; None otherwise."""
    name = str(machine.get("cpu") or "")
    mhz, cores = machine.get("base_mhz"), machine.get("cores")
    m = re.search(r"Intel.*Core.*\bi[3579]-(\d{4,5})", name)
    if not (mhz and cores and m):
        return None
    num = m.group(1)
    gen = int(num[:2]) if len(num) == 5 else int(num[0])
    if gen >= 12 or gen < 4:          # 12th gen on mixes P and E cores (different FMA width); before 4th: no FMA
        return None
    return cores * mhz / 1000 * 32


def _gb(mb: float | None) -> str:
    return "–" if mb is None else (f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB")


# ------------------------------------------------------------------------------------------- build
def build(snap: dict, state: dict | None, config: dict | None, models: dict, tracker: ActivityTracker,
          internal: bool = False, show_rate: bool = False, facts: dict | None = None,
          state_age: float | None = None) -> None:
    """Fill snap["workloads"], snap["need"], snap["chip"] and the evidence fields.  Never copies /api/state as is.

    state is SayGuard's last good /api/state (the caller keeps it for a few seconds when a read is slow: Whisper and
    the LLM's loading hold Python's lock), or None when there is none.  Then nothing is made up: where a model runs
    comes from the config, its light from the activity signals, and the counts show as unknown."""
    st = state or {}
    cfg = config or {}
    facts = facts or {}
    show_rate = show_rate or internal
    sg = snap.get("sayguard") or {}
    sg_found = bool(sg.get("found"))
    backends = (facts.get("backend") or {}) if sg_found else {}     # a stopped SayGuard's config proves nothing
    groups = sg.get("groups") or None
    dash = snap.get("dashboard") or {}
    chip = st.get("chip") or {}
    users = set(chip.get("users") or [])
    active = set(chip.get("active") or [])
    cams = st.get("cameras") or {}
    src = facts.get("sources") or {}
    n_cam = len(cfg.get("cameras") or []) or src.get("n") or len(cams) or None
    online = sum(1 for c in cams.values() if c.get("online")) if state else None
    chip_code = chip.get("code") if state else None
    chip_err = chip_code if chip_code not in ("ok", "disabled", "loading", "idle", None) else None
    children = (sg.get("children") or {}).get("names") or []
    if state_age is not None:
        snap["state_age_s"] = round(state_age, 1)

    def g(*keys):
        if not groups:
            return None
        return sum((groups.get(k) or {}).get("cores", 0.0) for k in keys)

    # activity signals (all qualitative: which model is attached, a counter that went up)
    for k in AI_KEYS:
        if CHIP_USER[k] in active:
            tracker.bump(k)
    tracker.counter("asr", (st.get("asr") or {}).get("calls"))
    tracker.counter("verify", (st.get("verifier") or {}).get("checked"))
    if (st.get("verifier") or {}).get("queue"):
        tracker.bump("verify")
    if any(n.lower().startswith("ffmpeg") for n in children):
        tracker.bump("asr_host")
        tracker.bump("asr", 6.0)

    wl: list[dict] = []

    # ---------------- AI models
    def ai(key, title, model, op_gflop, op_per, job_gflop, job_what, host_what, sect_name):
        sect = st.get(sect_name) if sect_name else None
        sect = sect if isinstance(sect, dict) else None
        where = _where(key, st, backends)
        off = (facts.get("enabled") or {}).get(key, True) is False or (sect or {}).get("code") == "disabled"
        err = None
        if state and not off:
            err = chip_err if where == "ugen" else None
            err = err or _err(sect)
            if key == "detect":
                err = err or _err(st.get("detector_state"))
        sect_ld = (sect or {}).get("code") == "loading" or (sect or {}).get("state") == "loading"
        det_ld = key == "detect" and (st.get("detector_state") or {}).get("code") == "loading"
        loading = bool(state) and not off and not err and (sect_ld or det_ld)
        loaded = bool(state) and not off and not err and not loading and CHIP_USER.get(key) in users
        if off:
            stt = "off"
        elif not state:
            stt = "active" if tracker.on(key) else "unknown"
        elif err:
            stt = "error"
        elif loading:
            stt = "waiting"
        elif key == "detect":
            stt = "active" if (loaded or where != "ugen") and online else "idle"
        elif where == "ugen" and not loaded:
            stt = "active" if tracker.on(key) else "waiting"
        else:
            stt = "active" if tracker.on(key) else "idle"
        mf = models.get(key) or {}
        if where == "ugen" and state and not off and not err:
            what = (_bi("model file size · loaded on the UGen300", "模型檔大小 · 已載入 UGen300") if loaded else
                    _bi("model file size · loading", "模型檔大小 · 載入中") if loading else
                    _bi("model file size · loads on first use", "模型檔大小 · 用到才載入"))
        else:
            what = _bi("model file size", "模型檔大小")
        w = {
            "key": key, "ai": True, "where": where, "title": title, "model": model, "state": stt, "loaded": loaded,
            "op": {"gflop": op_gflop, "per": op_per} if op_gflop is not None else None,
            "job": {"gflop": job_gflop, "what": job_what} if job_gflop is not None else None,
            "mem": {"mb": mf.get("mb"), "what": what},
            "host": {"cores": None, "what": host_what},
            "spark": None,
        }
        if off:
            w["note"] = _bi("turned off in SayGuard's config", "SayGuard 設定裡關閉")
        elif err:
            w["note"] = _status(err)
        elif loading:
            w["note"] = _status("loading")
        elif stt == "waiting":
            w["note"] = _bi("loads on first use", "第一次用到才載入")
        elif not state:
            w["note"] = _bi("SayGuard's status not read", "還沒讀到 SayGuard 的狀態")
        wl.append(w)
        return w

    cams_en = f"{n_cam} cameras" if n_cam else "cameras"
    cams_zh = f"{n_cam} 支攝影機" if n_cam else "攝影機"
    det = ai("detect", _bi("Image recognition (object detection)", "影像辨識（物件偵測）"),
             _bi(f"YOLOv8s · heads & hard hats · 640×640 · " + (f"{online} of {n_cam} cameras live" if online is not None and n_cam else cams_en),
                 f"YOLOv8s · 人頭與安全帽 · 640×640 · " + (f"{n_cam} 支攝影機中 {online} 支在線" if online is not None and n_cam else cams_zh)),
             YOLO_GFLOP, _bi("per frame", "每張畫面"),
             YOLO_GFLOP * n_cam if n_cam else None,
             _bi(f"one frame from each of the {n_cam} cameras", f"{n_cam} 支攝影機各一張畫面"),
             _bi("frame prep (resize) and chip I/O: in Image processing", "畫面前處理（縮放）與晶片收送：算在「影像處理」"), None)
    v = st.get("verifier") or {}
    ver = ai("verify", _bi("Hard-hat double-check", "安全帽複核"),
             _bi("CLIP ViT-B/32" + (f" · {v.get('checked', 0)} alerts checked, {v.get('false_alarms', 0)} false alarms removed" if state else ""),
                 "CLIP ViT-B/32" + (f" · 已複核 {v.get('checked', 0)} 則警報，濾掉 {v.get('false_alarms', 0)} 則誤報" if state else "")),
             CLIP_GFLOP, _bi("per alert crop", "每張警報裁切"),
             CLIP_GFLOP, _bi("one check per hard-hat alert", "每則安全帽警報複核一次"),
             _bi("crop resize + 2×512 score: tiny, on CPU", "裁切縮放＋2×512 評分：極少，在 CPU"), "verifier")
    a = st.get("asr") or {}
    windows = max(1, -(-SPEECH_S // 10))
    if is_sensevoice(a, facts):
        asr = ai("asr", _bi("Speech recognition", "語音辨識"),
                 _bi("SenseVoice-Small (encoder on the chip)" + (f" · {a.get('calls', 0)} voice commands so far" if state else ""),
                     "SenseVoice-Small（編碼器在晶片上）" + (f" · 至今 {a.get('calls', 0)} 次語音指令" if state else "")),
                 SENSEVOICE_WIN_GFLOP, _bi("per 10 s of audio (estimate)", "每 10 秒音訊（估算）"),
                 SENSEVOICE_WIN_GFLOP * windows,
                 _bi(f"one ~{SPEECH_S} s spoken rule: one window, no word-by-word decoding (estimate)",
                     f"一句約 {SPEECH_S} 秒的語音規則：一個窗、不逐字解碼（估算）"),
                 _bi(f"audio convert, features and the CTC output layer (~{SENSEVOICE_HOST_GFLOP:g} GFLOP) on CPU, only while you speak",
                     f"音訊轉檔、特徵和 CTC 輸出層（約 {SENSEVOICE_HOST_GFLOP:g} GFLOP）在 CPU，只在講話時"), "asr")
    else:
        asr = ai("asr", _bi("Speech recognition", "語音辨識"),
                 _bi("Whisper-Small" + (f" · {a.get('calls', 0)} voice commands so far" if state else ""),
                     "Whisper-Small" + (f" · 至今 {a.get('calls', 0)} 次語音指令" if state else "")),
                 WHISPER_WIN_GFLOP, _bi("per 10 s of audio (estimate)", "每 10 秒音訊（估算）"),
                 WHISPER_WIN_GFLOP * windows + WHISPER_TOK_GFLOP * SPEECH_TOK,
                 _bi(f"one ~{SPEECH_S} s spoken rule (estimate)", f"一句約 {SPEECH_S} 秒的語音規則（估算）"),
                 _bi("audio convert (ffmpeg) on CPU, only while you speak", "音訊轉檔（ffmpeg）在 CPU，只在講話時"), "asr")
    llm = ai("llm", _bi("Language model (speech → safety rule)", "語言模型（語音 → 安全規則）"),
             _bi("Qwen2.5-1.5B-Instruct · 1.5 B parameters", "Qwen2.5-1.5B-Instruct · 15 億參數"),
             QWEN_TOK_GFLOP, _bi("per token", "每個 token"),
             QWEN_TOK_GFLOP * (RULE_PROMPT_TOK + RULE_ANSWER_TOK),
             _bi(f"one rule: ~{RULE_PROMPT_TOK} prompt + ~{RULE_ANSWER_TOK} answer tokens (estimate)",
                 f"一條規則：約 {RULE_PROMPT_TOK} 提示＋約 {RULE_ANSWER_TOK} 回答 token（估算）"),
             _bi("reads the answer token by token: in Image processing", "逐字讀回答案：算在「影像處理」"), "llm")
    ov_state = st.get("open_vocab") if isinstance(st.get("open_vocab"), dict) else {}
    if sg_found and ((facts.get("enabled") or {}).get("openvocab") or ov_state.get("code") not in (None, "disabled")):
        ai("openvocab", _bi("Open-vocabulary detection", "開放詞彙偵測"),
           _bi("objects named in a rule", "規則裡指定的物件"), None, None, None, None,
           _bi("see Image processing", "見「影像處理」"), "open_vocab")
    kids = sg.get("children") or {}
    if any(n.lower().startswith("ffmpeg") for n in children):
        asr["host"]["cores"] = kids.get("cores")

    # ---------------- laptop CPU / GPU
    split = groups is not None
    need_admin = _bi("needs administrator to split", "要系統管理員才能拆開")
    sg_mem_mb = (sg.get("private") or sg.get("rss") or 0) / 2**20 if sg_found else None
    sg_avg = tracker.avg("sg_cores", sg.get("cores")) if sg_found else None
    busy = (online or 0) > 0 if state else bool(sg_found and (sg_avg or 0) > 0.1)
    clients = sg.get("http_clients")
    local_clients = sg.get("http_clients_local")
    main_avg = tracker.avg("main", g("main")) if split else None
    edge_avg = tracker.avg("edge", dash.get("cores")) if dash.get("procs") else None
    vid = {
        "key": "video", "ai": False, "where": "cpu", "state": "active" if busy else "idle",
        "title": _bi("Video decoding", "影片解碼"),
        "model": _bi(f"{n_cam or ''} H.264 streams · FFmpeg, software".strip(), f"{n_cam or ''} 路 H.264 · FFmpeg 軟體解碼".strip()),
        "op": None, "op_note": _bi("no AI model", "沒有 AI 模型"), "need": None, "job": None,
        "mem": {"mb": None, "what": _bi("inside SayGuard's process", "在 SayGuard 處理程序裡")},
        "host": {"cores": g("decode"), "what": _bi("FFmpeg decoder threads", "FFmpeg 解碼執行緒") if split else need_admin},
    }
    proc = {
        "key": "imgproc", "ai": False, "where": "cpu", "state": "active" if busy else "idle",
        "title": _bi("Image processing", "影像處理"),
        "model": _bi("resize · face blur · boxes · JPEG tiles · rules · chip I/O",
                     "縮放 · 人臉模糊 · 畫框 · JPEG 畫面 · 規則 · 晶片收送"),
        "op": None, "op_note": _bi("no AI model", "沒有 AI 模型"), "need": None, "job": None,
        "mem": {"mb": sg_mem_mb, "what": _bi("whole SayGuard process (all its CPU work)", "整個 SayGuard 處理程序（所有 CPU 工作）")},
        "host": {"cores": g("python", "opencv", "blas", "other") if split else sg.get("cores"),
                 "what": _bi("Python, OpenCV and HailoRT threads", "Python、OpenCV、HailoRT 執行緒") if split
                 else _bi("whole SayGuard process (run as administrator to split)", "整個 SayGuard 處理程序（系統管理員才能拆開）")},
    }
    srv_on = sg_found and ((clients or 0) > 0 or (main_avg or 0) > 0.005)
    srv = {
        "key": "server", "ai": False, "where": "cpu", "state": "active" if srv_on else "idle",
        "title": _bi("Web server", "網頁伺服器"),
        "model": _bi("sends the live tiles and status to the dashboard" + (f" · {clients} connection{'' if clients == 1 else 's'}" if clients else ""),
                     "把即時畫面和狀態送給儀表板" + (f" · {clients} 條連線" if clients else "")),
        "op": None, "op_note": _bi("no AI model", "沒有 AI 模型"), "need": None, "job": None,
        "mem": {"mb": None, "what": _bi("inside SayGuard's process", "在 SayGuard 處理程序裡")},
        "host": {"cores": g("main"), "what": _bi("main thread", "主執行緒") if split else need_admin},
    }
    gpu_en, gpu_zh = [], []
    if dash.get("gpu3d") is not None:
        gpu_en.append(f"GPU 3D {dash['gpu3d']:.0f}%")
        gpu_zh.append(f"GPU 3D 引擎使用率 {dash['gpu3d']:.0f}%")
    if dash.get("gpumem_mb"):
        gpu_en.append(f"GPU memory {_gb(dash['gpumem_mb'])}")
        gpu_zh.append(f"GPU 記憶體 {_gb(dash['gpumem_mb'])}")
    # Running = the dashboard page is open and receiving, or Edge is clearly drawing.  Whether Edge draws is judged on
    # ~8 s means with a gap between on and off, so the light and the note do not blink with Windows' 15.6 ms ticks.
    edge_gpu = tracker.avg("edge_gpu", dash.get("gpu3d")) if dash.get("procs") else None
    receiving = bool(dash.get("procs")) and (local_clients or 0) > 0
    drawing = tracker.latch("edge_draw", on=(edge_avg or 0) > 0.1 or (edge_gpu or 0) > 2,
                            off=(edge_avg or 0) < 0.05 and (edge_gpu or 0) < 0.5)
    dsh_state = "active" if dash.get("procs") and drawing else ("open" if receiving else "idle")
    dsh = {
        "key": "dashboard", "ai": False, "where": "cpugpu", "state": dsh_state, "receiving": receiving,
        "title": _bi("Dashboard rendering", "儀表板渲染"),
        "model": _bi(f"Microsoft Edge · {n_cam} live tiles" if n_cam else "Microsoft Edge",
                     f"Microsoft Edge · {n_cam} 格即時畫面" if n_cam else "Microsoft Edge"),
        "op": None, "op_note": _bi("no AI: shows ready-made JPEG tiles", "沒有 AI：只顯示做好的 JPEG"), "need": None, "job": None,
        "mem": {"mb": (dash.get("private") or dash.get("rss") or 0) / 2**20 if dash.get("procs") else None,
                "what": _bi("all Edge processes", "所有 Edge 處理程序")},
        "host": {"cores": dash.get("cores"),
                 "what": {"en": f"{dash.get('procs', 0)} Edge processes" + "".join(" · " + b for b in gpu_en),
                          "zh": f"{dash.get('procs', 0)} 個 Edge 處理程序" + "".join(" · " + b for b in gpu_zh)}},
    }
    if dsh_state == "open":
        dsh["note"] = _bi("Edge is barely drawing, as when its window is hidden or the screen is off",
                          "Edge 幾乎沒有在畫，視窗被遮住或螢幕關閉時就會這樣")
    aud = {"key": "asr_host", "ai": False, "where": "cpu", "hidden": True, "title": _bi("Audio convert", "音訊轉檔"),
           "state": "active" if tracker.on("asr_host") else "idle", "host": {"cores": kids.get("cores")}}
    for w in (vid, proc, srv, dsh):
        w["spark"] = (w.get("host") or {}).get("cores")
    wl += [vid, proc, srv, dsh, aud]

    # ---------------- rate-based demand (configured, not measured): only when allowed
    fps_cfg = cfg.get("fps_target")
    if show_rate and fps_cfg and n_cam:
        det["need"] = {"gflops": YOLO_GFLOP * n_cam * fps_cfg,
                       "basis": _bi(f"{n_cam} cameras × {fps_cfg:g} frames/s set in the config (not measured)",
                                    f"{n_cam} 支攝影機 × 設定的每秒 {fps_cfg:g} 張（不是量測值）")}

    # ---------------- measured on the chip: internal view only
    if internal and state:
        s = st.get("stats") or {}
        h = st.get("hailo") or {}
        fps = s.get("frames_per_s")
        bits = []
        if fps is not None:
            bits.append(f"measured {fps:.1f} frames/s = {fps * YOLO_GFLOP:,.0f} GFLOP/s")
        if s.get("det_batch_ms") is not None:
            bits.append(f"batch {s['det_batch_ms']:.0f} ms × {s.get('batch_size', 0):.1f}")
        if h.get("load_batch8_pct") is not None:
            bits.append(f"est. load {h['load_batch8_pct']:.0f}% of Hailo ref (b8)")
        cf = [c.get("fps") for c in cams.values() if c.get("online") and c.get("fps") is not None]
        if cf:
            bits.append(f"per camera {min(cf):.1f}–{max(cf):.1f} fps")
        det["internal"] = " · ".join(bits)
        det["spark"] = fps
        if v.get("avg_ms") is not None:
            ver["internal"] = f"avg {v['avg_ms']:.0f} ms per check · queue {v.get('queue', 0)}"
        if a.get("avg_ms") is not None:
            asr["internal"] = f"avg {a['avg_ms']:.0f} ms per transcription"
        llm["internal"] = "no timing in /api/state (only per request)"
        for w in (ver, asr, llm):
            w["spark"] = 1.0 if CHIP_USER[w["key"]] in active else 0.0

    snap["workloads"] = wl
    if n_cam:
        snap["sources"] = {"n": n_cam}
        if src.get("n") == n_cam and (src.get("rtsp") or 0) + (src.get("file") or 0) == n_cam:
            snap["sources"].update(rtsp=src["rtsp"], file=src["file"])

    # ---------------- KPI 2: how much AI work
    machine = snap.get("machine") or {}
    peak = cpu_peak_gflops(machine)
    ghz = (machine.get("base_mhz") or 0) / 1000
    turbo = cpu_turbo_mhz(machine)
    tpeak = peak * turbo / machine["base_mhz"] if peak and turbo and turbo > machine["base_mhz"] else None
    clk_en = f"{turbo / 1000:.1f} GHz turbo to {ghz:.1f} GHz base clock" if tpeak else f"{ghz:.1f} GHz base clock"
    clk_zh = f"{turbo / 1000:.1f} GHz 最高時脈～{ghz:.1f} GHz 基礎時脈" if tpeak else f"{ghz:.1f} GHz 基礎時脈"
    if det.get("need"):
        gfs = det["need"]["gflops"]
        x = (f"{gfs / tpeak:.1f}–{gfs / peak:.1f}" if tpeak else f"{gfs / peak:.1f}") if peak else ""
        cmp_en = f" · about {x}× the laptop CPU's theoretical FP32 peak ({clk_en})" if peak else ""
        cmp_zh = f" · 約是筆電 CPU FP32 理論峰值的 {x} 倍（{clk_zh}）" if peak else ""
        snap["need"] = {"gflops": gfs,
                        "label": _bi("AI compute the configured frame rate needs", "設定的每秒張數需要的 AI 算力"),
                        "basis": {"en": f"YOLOv8s {YOLO_GFLOP} GFLOP × {n_cam} cameras × {fps_cfg:g} frames/s set in the "
                                        f"config; the actual rate may be lower{cmp_en}",
                                  "zh": f"YOLOv8s {YOLO_GFLOP} GFLOP × {n_cam} 支 × 設定的每秒 {fps_cfg:g} 張；"
                                        f"實際每秒張數可能較低{cmp_zh}"}}
    elif n_cam:
        job = YOLO_GFLOP * n_cam
        t = (f"{job / tpeak:.2f}–{job / peak:.2f}" if tpeak else f"{job / peak:.2f}") if peak else ""
        cmp_en = f" · even at the laptop CPU's theoretical FP32 peak this alone would take {t} s ({clk_en})" if peak else ""
        cmp_zh = f" · 筆電 CPU 就算以 FP32 理論峰值計，光這些也要算 {t} 秒（{clk_zh}）" if peak else ""
        snap["need"] = {"gflop": job, "per_op": True,
                        "label": _bi(f"AI work to analyse one frame from each of the {n_cam} cameras",
                                     f"{n_cam} 支攝影機各分析一張畫面需要的 AI 運算"),
                        "basis": {"en": f"YOLOv8s {YOLO_GFLOP} GFLOP × {n_cam}, again for every new frame{cmp_en}",
                                  "zh": f"YOLOv8s {YOLO_GFLOP} GFLOP × {n_cam}，每張新畫面都要再算一次{cmp_zh}"}}
    else:
        snap["need"] = {"gflop": YOLO_GFLOP, "per_op": True,
                        "label": _bi("AI work to analyse one camera frame", "分析一張攝影機畫面需要的 AI 運算"),
                        "basis": _bi(f"YOLOv8s {YOLO_GFLOP} GFLOP per frame", f"YOLOv8s 每張 {YOLO_GFLOP} GFLOP")}

    # ---------------- the chip box
    loaded = [w for w in wl if w.get("ai") and w.get("loaded")]
    loaded_mb = sum((models.get(w["key"]) or {}).get("mb") or 0 for w in loaded)
    n_loaded = len(loaded)
    if not state:
        sub = _bi("status unknown", "狀態未知")
    elif chip_err:
        sub = _status(chip_err)
    else:
        sub = {"en": f"{n_loaded} model{'' if n_loaded == 1 else 's'} loaded · model files {_gb(loaded_mb)} · 8 GB on the chip",
               "zh": f"已載入 {n_loaded} 個模型 · 模型檔共 {_gb(loaded_mb)} · 晶片自帶 8 GB"}
    snap["chip"] = {"weights_mb": loaded_mb if state else None, "sub": sub, "spec": CHIP_SPEC, "code": chip_code}
    if peak:
        snap["cpu_peak_gflops"] = peak
        if tpeak:
            snap["cpu_peak_turbo_gflops"], snap["cpu_turbo_mhz"] = tpeak, turbo

    # ---------------- evidence for the facts panel
    if groups and "decode" in groups:
        n_dec = groups["decode"].get("threads")
        sg["decode_threads"] = n_dec
        sg["decode_note"] = _bi(f"{n_dec} are FFmpeg decoder threads", f"其中 {n_dec} 條是 FFmpeg 解碼執行緒")
    if sg.get("chip_runtime") is not None:
        sg["loaded_hint"] = (_bi("HailoRT, the UGen300's runtime, is loaded", "有載入 UGen300 的執行環境 HailoRT")
                             if sg["chip_runtime"] else _bi("HailoRT not seen", "沒看到 HailoRT"))
    snap["wl_hint"] = (_bi("Laptop side measured live from Windows · AI compute from published model figures",
                           "筆電端由 Windows 即時量測 · AI 運算量取自公開模型數據"))
