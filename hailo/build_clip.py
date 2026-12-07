"""CLIP ViT-B/32 image encoder -> Hailo-10H HEF with the Dataflow Compiler (DFC 5.4.0).

Recipe and pipeline (matching hailo/build_helmet.py and hailo/clip_probe_int8.py):
  1. Preprocessing boundary:
     - Geometry: Resize(224, bicubic) + CenterCrop(224) is done on the HOST. Bounding box crops vary
       in size and aspect ratio, so the host CPU extracts and resizes the crop. A Hailo backend in
       sayguard/verify.py (not there yet) must apply only this geometry, not CLIP's normalization.
     - Normalization: Packaged inside the HEF and done on the CHIP (normalization1 in model script).
       The chip receives raw [0, 255] RGB uint8 pixels; on-chip normalization applies:
       mean = [122.771, 116.746, 104.094], std = [68.501, 66.632, 70.323] (OpenAI CLIP ViT-B/32 stats).
  2. Calibration data:
     - Drawn ONLY from the TRAINING split of yesno_crops_trainval.npz (or yesno_crops.npz).
     - 64 crops (32 class 0 "no helmet", 32 class 1 "helmet"), evenly sampled from train_x.
     - val: not used for calibration; it is where the probe head picks its weight decay and where the
       cosine stage measures the emulator. test: held out, never read here.
  3. Model script: the Model Zoo v5.4.0 clip_vit_b_32_image_encoder.alls as is (optimization_level=0,
     compression_level=0, calibset_size=64). --level overrides the optimization level only.
  4. Stages:
     parse    Model Zoo ONNX (hailomz parse) or --onnx -> clip_vit_b_32.har
     optimize HAR + 64 training crops -> clip_vit_b_32_optimized.har (INT8)
              + clip_vit_b_32_optimize.json (calibration indices, npz sha256, model script, DFC version)
     compile  optimized HAR -> clip_vit_b_32.hef (+ compiled_model.har for profiler)
              + clip_vit_b_32_build.json (build record: the optimize record + HEF size and sha256)
              with --install: copies the HEF to $SAYGUARD_WORK/models/clip_vit_b_32.hef
     cosine   optimized HAR on the emulator (SDK_FP_OPTIMIZED and SDK_QUANTIZED) over the val crops
              -> clip_hef_int8.json: mean cosine to the PyTorch features stored in the npz

Usage:
  python hailo/build_clip.py parse [--onnx <path>] [--har <path>] [--input-name <name>]
  python hailo/build_clip.py optimize [--har <path>] [--npz <path>] [--calib-size 64] [--level N]
  python hailo/build_clip.py compile [--har <path>] [--performance] [--install] [--install-path <path>]
  python hailo/build_clip.py cosine [--har <path>] [--npz <path>] [--split val] [--out <json>]
  python hailo/build_clip.py all [--onnx <path>] [--npz <path>] [--install]

Run with the DFC on Colab (T4, 2026-11-18), from this file at commit ac49d7b (only this docstring
changed since): parse (hailomz), optimize, compile without --performance, cosine. Never run with the
DFC: compile --performance, and parse --onnx (its input name and shape are a guess, and the Model Zoo
script names hailomz's layers, e.g. conv1, which another translation may not have).

Paths: SAYGUARD_WORK (default /mnt/d/ugen-work or D:/ugen-work), HAILO_BUILD (~/hailo/build),
HAILO_MODEL_ZOO (~/hailo/hailo_model_zoo, check out tag v5.4.0). Environment: hailo/setup_dfc.sh
(DFC 5.4.0); on Colab: hailo/colab_build_clip.ipynb.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

# Lazy import ClientRunner so `--help` and unit tests work on machines without DFC
try:
    from hailo_sdk_client import ClientRunner
except ImportError:
    ClientRunner = None  # type: ignore[assignment,misc]


def _detect_work() -> Path:
    if "SAYGUARD_WORK" in os.environ:
        return Path(os.environ["SAYGUARD_WORK"])
    for p in (Path("D:/ugen-work"), Path("/mnt/d/ugen-work")):
        if p.exists():
            return p
    return Path("D:/ugen-work" if os.name == "nt" else "/mnt/d/ugen-work")


WORK = _detect_work()
BUILD = Path(os.environ.get("HAILO_BUILD", Path.home() / "hailo" / "build"))
ZOO = Path(os.environ.get("HAILO_MODEL_ZOO", Path.home() / "hailo" / "hailo_model_zoo"))

NAME = "clip_vit_b_32"
ZOO_NAME = "clip_vit_b_32_image_encoder"
ZOO_TAG = "v5.4.0"
HW = "hailo10h"
DEFAULT_NPZ = WORK / "datasets" / "clip_calib" / "yesno_crops_trainval.npz"
ALT_NPZ = WORK / "results" / "yesno_crops.npz"
ZOO_ALLS = ZOO / "hailo_model_zoo" / "cfg" / "alls" / "generic" / f"{ZOO_NAME}.alls"

# Built-in fallback when the Model Zoo clone is not present: a copy of
# hailo_model_zoo/cfg/alls/generic/clip_vit_b_32_image_encoder.alls at tag v5.4.0.
# 255 * [0.48145466, 0.4578275, 0.40821073] = [122.7709, 116.7460, 104.0937]
# 255 * [0.26862954, 0.26130258, 0.27577711] = [68.5005, 66.6322, 70.3232]
DEFAULT_MODEL_SCRIPT = """
norm1 = normalization([122.7709383, 116.7460125, 104.09373615000001], [68.5005327, 66.6321579, 70.32316304999999])
model_optimization_flavor(optimization_level=0, compression_level=0)
quantization_param({ew_add*}, precision_mode=a16_w16)
quantization_param({norm*}, precision_mode=a16_w16)
quantization_param([slice1], precision_mode=a16_w16)
quantization_param([conv1, format_conversion1], precision_mode=a16_w16)
pre_quantization_optimization(layer_norm_decomposition, equalization=disabled, bit_decomposition_mode=uniform_precision)
model_optimization_config(calibration, calibset_size=64)
""".strip()


def require_runner():
    """Ensure hailo_sdk_client is installed."""
    if ClientRunner is None:
        sys.exit("Error: hailo_sdk_client is not installed. Please run inside a DFC venv (Linux x86/WSL/Colab). "
                 "See hailo/setup_dfc.sh for installation instructions.")


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_env() -> dict:
    """Versions that identify a build: DFC, Model Zoo checkout, this script, Python."""
    info: dict = {"build_clip_py_sha256": sha256_file(__file__), "python": platform.python_version(),
                  "platform": platform.platform()}
    try:
        from importlib.metadata import version
        info["dfc_version"] = version("hailo_dataflow_compiler")
    except Exception as e:  # noqa: BLE001 - recorded, not fatal
        info["dfc_version"] = f"unknown ({type(e).__name__})"
    for key, cmd in (("model_zoo_commit", ["git", "-C", str(ZOO), "rev-parse", "HEAD"]),
                     ("model_zoo_tag", ["git", "-C", str(ZOO), "describe", "--tags", "--always"])):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
            info[key] = r.stdout.strip() if r.returncode == 0 else None
        except FileNotFoundError:
            info[key] = None
    info["model_script_source"] = str(ZOO_ALLS) if ZOO_ALLS.exists() else "built-in copy (v5.4.0)"
    if info["model_zoo_tag"] and info["model_zoo_tag"] != ZOO_TAG:
        print(f"[build_clip] Warning: Model Zoo checkout is {info['model_zoo_tag']}, not {ZOO_TAG} (the release "
              f"that matches DFC 5.4.0): git -C {ZOO} fetch --depth 1 origin tag {ZOO_TAG} && "
              f"git -C {ZOO} checkout {ZOO_TAG}", file=sys.stderr)
    return info


def write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"[build_clip] Wrote {path}", flush=True)
    return path


def resolve_calib_npz(npz_path: str | Path | None = None) -> Path:
    """Find the calibration npz file."""
    if npz_path:
        p = Path(npz_path)
        if p.is_file():
            return p
        raise FileNotFoundError(f"Specified calibration npz does not exist: {p}")
    candidates = [
        DEFAULT_NPZ,
        ALT_NPZ,
        Path("datasets/clip_calib/yesno_crops_trainval.npz"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return DEFAULT_NPZ


def calib_indices(y: np.ndarray, n: int = 64) -> np.ndarray:
    """Indices into the training split: n/2 per class, evenly spread (same as clip_probe_int8.emulate)."""
    if n <= 0 or n % 2 != 0:
        raise ValueError(f"calibset size n must be a positive even integer, got {n}")
    per_class = n // 2
    idx_0 = np.flatnonzero(y == 0)
    idx_1 = np.flatnonzero(y == 1)
    if len(idx_0) < per_class or len(idx_1) < per_class:
        raise ValueError(f"Insufficient training crops: found {len(idx_0)} class 0 and {len(idx_1)} class 1; need {per_class} each.")
    pick_0 = idx_0[np.linspace(0, len(idx_0) - 1, per_class).astype(int)]
    pick_1 = idx_1[np.linspace(0, len(idx_1) - 1, per_class).astype(int)]
    return np.concatenate([pick_0, pick_1])


def calib_set(npz_path: str | Path, n: int = 64) -> np.ndarray:
    """Load calibration crops strictly from the training split.

    Evenly draws n/2 crops from class 0 and n/2 crops from class 1.
    Input images are uint8 RGB in [0, 255] of shape (n, 224, 224, 3);
    normalization is carried out on-chip via normalization1.
    """
    if n <= 0 or n % 2 != 0:
        raise ValueError(f"calibset size n must be a positive even integer, got {n}")
    path = Path(npz_path)
    if not path.is_file():
        raise FileNotFoundError(f"Calibration npz not found at {path}. Place it at SAYGUARD_WORK/datasets/clip_calib/")
    data = np.load(path)
    if "train_y" not in data or "train_x" not in data:
        raise KeyError(f"Expected 'train_x' and 'train_y' in {path}, found: {data.files}")
    pick = calib_indices(data["train_y"], n)
    calib = data["train_x"][pick].astype(np.float32)

    if calib.ndim != 4 or calib.shape[1:] != (224, 224, 3):
        raise ValueError(f"Unexpected calibration shape: {calib.shape}, expected ({n}, 224, 224, 3)")
    if calib.max() <= 1.0:
        print("[build_clip] Warning: calibration images have max <= 1.0; raw [0, 255] RGB is expected for on-chip normalization.", file=sys.stderr)

    print(f"[build_clip] Loaded calibration set: {calib.shape}, dtype {calib.dtype}, "
          f"min={calib.min():.0f}, max={calib.max():.0f}, per_class={n // 2}", flush=True)
    return calib


def get_model_script(level: int | None = None, calib_size: int = 64, extra: list[str] = ()) -> str:
    """Produce the .alls model script for INT8 quantization.

    level=None keeps the Model Zoo's model_optimization_flavor line as is (level 0, compression 0).
    An explicit level replaces it, keeping compression_level=0. The calibration line is always
    rewritten with calib_size, so neither directive appears twice.
    """
    if ZOO_ALLS.exists():
        raw = ZOO_ALLS.read_text(encoding="utf-8").strip()
    else:
        raw = DEFAULT_MODEL_SCRIPT

    filtered = [
        line for line in raw.splitlines()
        if not line.strip().startswith("model_optimization_config(calibration")
        and (level is None or not line.strip().startswith("model_optimization_flavor("))
    ]
    lines = ["\n".join(filtered).strip()]
    if level is not None:
        lines.append(f"model_optimization_flavor(optimization_level={level}, compression_level=0)")
    lines.append(f"model_optimization_config(calibration, calibset_size={calib_size})")
    lines.extend(extra)
    script = "\n".join(lines).strip() + "\n"
    return script


def parse(onnx_path: str | None = None, har_path: str | None = None, input_name: str = "input") -> Path:
    """Stage 1: Translate ONNX / Model Zoo into HAR."""
    require_runner()
    BUILD.mkdir(parents=True, exist_ok=True)
    out_har = BUILD / f"{NAME}.har"

    if har_path:
        p = Path(har_path)
        if not p.is_file():
            raise FileNotFoundError(f"Specified HAR not found: {har_path}")
        print(f"[build_clip] Using existing HAR: {p}")
        if p.resolve() != out_har.resolve():
            shutil.copyfile(p, out_har)
        return out_har

    if onnx_path:
        p = Path(onnx_path)
        if not p.is_file():
            raise FileNotFoundError(f"Specified ONNX not found: {onnx_path}")
        print(f"[build_clip] Parsing ONNX model: {p}")
        runner = ClientRunner(hw_arch=HW)
        # Standard input shape for CLIP ViT-B/32 image encoder: (1, 3, 224, 224)
        runner.translate_onnx_model(str(p), NAME, net_input_shapes={input_name: [1, 3, 224, 224]})
        runner.save_har(str(out_har))
        print(f"[build_clip] Saved HAR to {out_har}")
        return out_har

    # hailomz parse has no output-path option: it writes <model name>.har into its working directory
    # (results_dir "./" in hailo_model_zoo/base_parsers.py, v5.4.0), so run it inside BUILD.
    zoo_har = BUILD / f"{ZOO_NAME}.har"
    zoo_har.unlink(missing_ok=True)   # never pick up the HAR of an earlier run
    print(f"[build_clip] Running hailomz parse {ZOO_NAME} in {BUILD}...", flush=True)
    cmd = ["hailomz", "parse", ZOO_NAME, "--hw-arch", HW]
    try:
        r = subprocess.run(cmd, cwd=str(BUILD), capture_output=True, text=True)
    except FileNotFoundError:
        raise RuntimeError("hailomz is not on PATH (install the Model Zoo, see hailo/setup_dfc.sh), "
                           "or supply --onnx <path_to_clip_onnx> / --har <path_to_har>.") from None
    if r.returncode != 0 or not zoo_har.is_file():
        raise RuntimeError(f"hailomz parse failed (code {r.returncode}, {zoo_har} "
                           f"{'exists' if zoo_har.is_file() else 'missing'}):\n{r.stdout[-2000:]}\n{r.stderr[-4000:]}")
    shutil.copyfile(zoo_har, out_har)
    print(f"[build_clip] hailomz parse succeeded: {zoo_har} -> {out_har}")
    return out_har


def optimize(har_path: str | None = None, npz_path: str | None = None, level: int | None = None,
             calib_size: int = 64, extra: list[str] = (), tag: str = "") -> Path:
    """Stage 2: Quantize with 64 training crops from yesno_crops_trainval.npz."""
    require_runner()
    src_har = Path(har_path) if har_path else BUILD / f"{NAME}.har"
    if not src_har.is_file():
        raise FileNotFoundError(f"Base HAR not found at {src_har}. Run `parse` first.")

    calib_npz = resolve_calib_npz(npz_path)
    calib = calib_set(calib_npz, n=calib_size)
    script = get_model_script(level=level, calib_size=calib_size, extra=extra)

    script_path = BUILD / f"{NAME}{tag}.alls"
    script_path.write_text(script, encoding="utf-8")
    print(f"[build_clip] Model script ({script_path}):\n{script}")

    t0 = time.time()
    runner = ClientRunner(har=str(src_har))
    runner.load_model_script(script)
    print(f"[build_clip] Optimizing model (INT8 calibration)...", flush=True)
    runner.optimize(calib)

    out_har = BUILD / f"{NAME}{tag}_optimized.har"
    runner.save_har(str(out_har))
    print(f"[build_clip] Saved optimized HAR: {out_har}", flush=True)

    y = np.load(calib_npz)["train_y"]
    pick = calib_indices(y, calib_size)
    write_json(BUILD / f"{NAME}{tag}_optimize.json", {
        "env": build_env(),
        "hw_arch": HW,
        "base_har": src_har.name,
        "base_har_sha256": sha256_file(src_har),
        "calibration": {"npz": calib_npz.name, "npz_sha256": sha256_file(calib_npz), "split": "train",
                        "size": calib_size, "per_class": {"0": int((y[pick] == 0).sum()), "1": int((y[pick] == 1).sum())},
                        "train_indices": [int(i) for i in pick]},
        "model_script": script,
        "model_script_sha256": hashlib.sha256(script.encode("utf-8")).hexdigest(),
        "optimized_har": out_har.name,
        "optimize_seconds": round(time.time() - t0),
    })
    return out_har


def compile_hef(har_path: str | None = None, tag: str = "", performance: bool = False,
                install: bool = False, install_path: str | None = None) -> Path:
    """Stage 3: Compile optimized HAR into Hailo-10H HEF."""
    require_runner()
    src_har = Path(har_path) if har_path else BUILD / f"{NAME}{tag}_optimized.har"
    if not src_har.is_file():
        raise FileNotFoundError(f"Optimized HAR not found at {src_har}. Run `optimize` first.")

    t0 = time.time()
    runner = ClientRunner(har=str(src_har))
    if performance:
        runner.load_model_script("performance_param(compiler_optimization_level=max)", append=True)
        tag += "_perf"

    print(f"[build_clip] Compiling HEF for {HW}...", flush=True)
    hef_bytes = runner.compile()
    out_hef = BUILD / f"{NAME}{tag}.hef"
    out_hef.write_bytes(hef_bytes)

    compiled_har = BUILD / f"{NAME}{tag}_compiled_model.har"
    runner.save_har(str(compiled_har))

    sha = hashlib.sha256(hef_bytes).hexdigest()
    print(f"[build_clip] Compiled HEF: {out_hef} ({len(hef_bytes) / 1e6:.2f} MB), SHA256: {sha}")

    # build record: the optimize record of this HAR (when it sits next to it) + the HEF
    opt_record = src_har.with_name(src_har.name.replace("_optimized.har", "_optimize.json"))
    record = json.loads(opt_record.read_text(encoding="utf-8")) if opt_record.is_file() and opt_record != src_har else {}
    record.setdefault("env", build_env())
    record.update({"optimized_har": src_har.name, "optimized_har_sha256": sha256_file(src_har),
                   "compiler_optimization_level_max": performance, "hef": out_hef.name,
                   "hef_bytes": len(hef_bytes), "hef_sha256": sha, "compile_seconds": round(time.time() - t0)})
    write_json(BUILD / f"{NAME}{tag}_build.json", record)

    if install or install_path:
        dest = Path(install_path) if install_path else WORK / "models" / f"{NAME}.hef"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if out_hef.resolve() != dest.resolve():
            shutil.copyfile(out_hef, dest)
        print(f"[build_clip] Installed HEF to {dest}")

    return out_hef


def unit(f: np.ndarray) -> np.ndarray:
    f = f.reshape(len(f), -1).astype(np.float32)
    return f / np.linalg.norm(f, axis=1, keepdims=True)


def cosine_to_reference(feats: np.ndarray, ref: np.ndarray) -> np.ndarray:
    """Per-crop cosine similarity between two feature sets of the same crops."""
    a, b = unit(feats), unit(ref)
    if a.shape != b.shape:
        raise ValueError(f"Feature shapes differ: {a.shape} vs {b.shape}")
    return (a * b).sum(1)


def cosine(har_path: str | None = None, npz_path: str | None = None, tag: str = "", split: str = "val",
           batch: int = 32, out: str | None = None) -> Path:
    """Stage 4: emulator features of the optimized HAR vs the PyTorch features in the npz.

    Writes the summary JSON and HAILO_BUILD/<out stem>.per_crop.npz with every crop's cosine per context.
    The test split is the held-out set (docs/results/README.md) and is refused here.
    """
    if split == "test":
        raise ValueError("The test split is held out; measure the emulator on 'val' (or 'train').")
    require_runner()
    from hailo_sdk_client import InferenceContext
    import tensorflow as tf

    src_har = Path(har_path) if har_path else BUILD / f"{NAME}{tag}_optimized.har"
    if not src_har.is_file():
        raise FileNotFoundError(f"Optimized HAR not found at {src_har}. Run `optimize` first.")
    npz = resolve_calib_npz(npz_path)
    d = np.load(npz)
    if f"{split}_x" not in d or f"{split}_torch" not in d:
        raise KeyError(f"Expected '{split}_x' and '{split}_torch' in {npz}, found: {d.files}")
    x, ref = d[f"{split}_x"], d[f"{split}_torch"]

    def dataset():
        # one infer call per context: calling infer per batch leaks memory in the emulator
        def gen():
            for i in range(len(x)):
                yield x[i].astype(np.float32), {"id": np.int32(i)}
        return tf.data.Dataset.from_generator(gen, output_signature=(
            tf.TensorSpec((224, 224, 3), tf.float32), {"id": tf.TensorSpec((), tf.int32)}))

    runner = ClientRunner(har=str(src_har))
    res: dict = {"crops": {split: int(len(x))}, "cosine_to_pytorch": {}, "cosine_to_pytorch_min": {},
                 "cosine_to_pytorch_p05": {}, "below_0_9": {}, "lowest_crops": {}, "seconds": {}}
    per_crop = {}
    for name, ctx_type in (("fp_optimized", InferenceContext.SDK_FP_OPTIMIZED),
                           ("quantized", InferenceContext.SDK_QUANTIZED)):
        t0 = time.time()
        with runner.infer_context(ctx_type) as ctx:
            f = np.asarray(runner.infer(ctx, dataset(), batch_size=batch))
        c = cosine_to_reference(f, ref)
        per_crop[name] = c
        res["cosine_to_pytorch"][name] = round(float(c.mean()), 4)
        res["cosine_to_pytorch_min"][name] = round(float(c.min()), 4)
        res["cosine_to_pytorch_p05"][name] = round(float(np.percentile(c, 5)), 4)
        res["below_0_9"][name] = int((c < 0.9).sum())
        res["lowest_crops"][name] = {f"{split}[{int(i)}]": round(float(c[i]), 4) for i in np.argsort(c)[:5]}
        res["seconds"][name] = round(time.time() - t0)
        print(f"[build_clip] {name}: mean cosine {c.mean():.4f}, min {c.min():.4f} ({split}[{int(c.argmin())}]), "
              f"{time.time() - t0:.0f}s", flush=True)

    # the build record of this very HAR (a re-run optimize or a --performance compile writes another one)
    har_sha = sha256_file(src_har)
    res["optimized_har_sha256"] = har_sha
    for rec in sorted(src_har.parent.glob(f"{NAME}*_build.json")):
        b = json.loads(rec.read_text(encoding="utf-8"))
        if b.get("optimized_har_sha256") == har_sha:
            res.setdefault("hef_sha256", {})[b.get("hef")] = b.get("hef_sha256")
            res["dfc_version"] = b.get("env", {}).get("dfc_version")
    if "hef_sha256" not in res:
        print(f"[build_clip] Warning: no *_build.json next to {src_har} was compiled from this HAR; "
              "hef_sha256 is not recorded.", file=sys.stderr)
    res["npz_sha256"] = sha256_file(npz)
    # how this HAR was quantized, from its optimize record (not assumed)
    opt_rec = src_har.with_name(src_har.name.replace("_optimized.har", "_optimize.json"))
    if opt_rec != src_har and opt_rec.is_file():
        o = json.loads(opt_rec.read_text(encoding="utf-8"))
        cal = o.get("calibration", {})
        res["calibration"] = {k: cal.get(k) for k in ("npz", "split", "size", "per_class")}
        res["model_script_sha256"] = o.get("model_script_sha256")
        how = (f"{cal.get('size')} {cal.get('split')} crops of {cal.get('npz')} as calibration, model script "
               f"sha256 {str(o.get('model_script_sha256'))[:12]}")
    else:
        how = "calibration and model script not recorded (no optimize record next to the HAR)"
    res["note"] = (f"hailo/build_clip.py cosine: {src_har.name} ({how}); cosine on the {len(x)} {split} crops "
                   "against PyTorch CLIP ViT-B/32 features of the same pixels (the test split is held out and not "
                   "used). Emulator (SDK_QUANTIZED models the chip's INT8 arithmetic, not SDK_BIT_EXACT), not "
                   "measured on the chip.")
    out_path = Path(out) if out else BUILD / "clip_hef_int8.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # per-crop arrays stay in HAILO_BUILD even when --out points into the repo
    BUILD.mkdir(parents=True, exist_ok=True)
    per_crop_path = BUILD / f"{out_path.stem}.per_crop.npz"
    np.savez(per_crop_path, **per_crop)
    res["per_crop_file"] = per_crop_path.name
    return write_json(out_path, res)


def main():
    ap = argparse.ArgumentParser(description="Compile CLIP ViT-B/32 image encoder to Hailo-10H HEF (A4, #18)")
    ap.add_argument("stage", choices=["parse", "optimize", "compile", "cosine", "all"], help="Stage to run")
    ap.add_argument("--onnx", help="Path to input ONNX file (for parse)")
    ap.add_argument("--har", help="Path to input HAR file (for parse/optimize/compile/cosine)")
    ap.add_argument("--input-name", default="input", help="Name of ONNX input tensor (default: input)")
    ap.add_argument("--npz", help="Path to yesno_crops_trainval.npz calibration file")
    ap.add_argument("--calib-size", type=int, default=64, help="Number of training calibration crops (default: 64)")
    ap.add_argument("--level", type=int, default=None,
                    help="Override the optimization level (default: keep the Model Zoo script's level 0)")
    ap.add_argument("--extra", action="append", default=[], help="Extra model script lines")
    ap.add_argument("--tag", default="", help="Suffix tag for output artifacts")
    ap.add_argument("--performance", action="store_true", help="Compile with compiler_optimization_level=max")
    ap.add_argument("--install", action="store_true", help="Copy compiled HEF to SAYGUARD_WORK/models/")
    ap.add_argument("--install-path", help="Custom destination path for --install")
    ap.add_argument("--split", default="val", help="npz split for the cosine stage (default: val)")
    ap.add_argument("--batch", type=int, default=32, help="Emulator batch size for the cosine stage")
    ap.add_argument("--out", help="Output JSON for the cosine stage (default: HAILO_BUILD/clip_hef_int8.json)")
    args = ap.parse_args()

    BUILD.mkdir(parents=True, exist_ok=True)
    if args.stage == "parse":
        parse(args.onnx, args.har, input_name=args.input_name)
    elif args.stage == "optimize":
        optimize(args.har, args.npz, level=args.level, calib_size=args.calib_size, extra=args.extra, tag=args.tag)
    elif args.stage == "compile":
        compile_hef(args.har, tag=args.tag, performance=args.performance, install=args.install, install_path=args.install_path)
    elif args.stage == "cosine":
        cosine(args.har, args.npz, tag=args.tag, split=args.split, batch=args.batch, out=args.out)
    elif args.stage == "all":
        har = parse(args.onnx, args.har, input_name=args.input_name)
        opt_har = optimize(str(har), args.npz, level=args.level, calib_size=args.calib_size, extra=args.extra, tag=args.tag)
        compile_hef(str(opt_har), tag=args.tag, performance=args.performance, install=args.install, install_path=args.install_path)


if __name__ == "__main__":
    main()
