"""SenseVoice-Small -> the files of `asr.backend: hailo_sensevoice` (sayguard/sensevoice.py): the encoder as a
Hailo-10H HEF (Hailo Dataflow Compiler 5.4.0) and the host files (SenseVoiceSmall_host.npz, tokens.txt).

Source: k2-fsa sherpa-onnx's export of FunAudioLLM SenseVoice-Small (iic/SenseVoiceSmall), the release asset
sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2 (model.onnx, tokens.txt). The weights are under the FunASR
Model Open Source License 1.1: attribute the source and authors, keep the model's name (THIRD_PARTY_NOTICES.txt).

Why the split (sayguard/sensevoice.py has the whole story): the chip gets only the 50-layer SAN-M encoder at a fixed
171 rows (4 prompt rows + 167 LFR frames = 10 s). The prompt embeddings, the CTC head (512 x 25055) and the front end
stay on the host in numpy. With the length fixed, every attention mask in the graph is a constant all-false
condition: `export` removes those Where nodes (140), and keeps MatMul + Add as they are (no Gemm fusion), which the
DFC parses as conv layers.

Stages:
  export   --sherpa DIR --out DIR   model.onnx -> SenseVoiceSmall_host.npz, tokens.txt and
                                    SenseVoiceSmall_encoder_T171.onnx (checked against the dynamic encoder)
  data     --clips DIR --sentences JSON --host DIR --out DIR
                                    calib.npy (256 inputs from the calib_* clips: all rates, half with pink noise
                                    at 15-30 dB SNR, half with the forced language prompt and half "auto", plus 6
                                    without speech) and evalset.npz (dev: calib clips at rate 100; test: eval clips,
                                    forced and auto). The clips: hailo/sensevoice_tts.ps1 (offline Windows voices).
  parse    --onnx FILE --work DIR   -> sv_parsed.har                                     (DFC, Linux)
  optimize --work DIR --variant V   calib.npy -> sv_opt_V.har                            (DFC)
  emulate  --work DIR --variant V [--which fp,q]   evalset.npz -> enc_V_fp.npy, enc_V_q.npy (float16)   (DFC)
  compile  --work DIR --variant V   -> SenseVoiceSmall_encoder.hef                        (DFC)
  score    --work DIR --host DIR --files enc_V_q.npy ...   CER of emulator outputs with SayGuard's own decoding

Run the DFC stages with the DFC venv (hailo/setup_dfc.sh), through a memory watchdog. What it took on 12/5 (DFC 5.4.0,
CPU only, a 32 GB machine):
  optimize  about 52 minutes; 20.5 GB while it works and over 24 GB while it writes the 4.9 GB HAR, which is why the
            TensorFlow graphs are dropped before save_har.
  emulate   the float context fits (about 21 GB, 11 minutes for 210 inputs); the quantized one needs more than 28 GB
            before its first batch, so the quantized model was measured on the UGen300 instead (sayguard/sensevoice.py
            through SayGuard's own /api/asr).
  compile   with the defaults (compiler_optimization_level 1, blind search) every bucket of about 3 layers spent
            close to an hour in parallel-mapping search on one core: over 12 hours for the whole encoder. COMPILE_SCRIPT
            (level 0, greedy resources at <= 80-85 %, the Model Zoo's recipe for big transformers such as deit_base)
            builds it in about 26 minutes: 70 contexts, about 211 MB. Speech runs once per spoken rule, so the speed
            given up does not matter.
The dev split decides between model scripts; the test split is reported, never tuned on.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

T = 171
HOST_FILE = "SenseVoiceSmall_host.npz"
ONNX_FILE = f"SenseVoiceSmall_encoder_T{T}.onnx"
HEF_FILE = "SenseVoiceSmall_encoder.hef"
IN_FEATS, IN_LEN, OUT_ENC = "/Concat_2_output_0", "/Add_output_0", "/encoder/tp_norm/Add_1_output_0"
CTC_W, CTC_B, EMBED = "onnx::MatMul_13464", "ctc.ctc_lo.bias", "embed.weight"

BASE_SCRIPT = """
model_optimization_flavor(optimization_level=0, compression_level=0)
model_optimization_config(calibration, batch_size=8, calibset_size=256)
pre_quantization_optimization(equalization, policy=enabled)
pre_quantization_optimization(ew_add_fusing, policy=disabled)
pre_quantization_optimization(matmul_correction, layers={matmul*}, correction_type=zp_comp_block)
model_optimization_config(negative_exponent, layers={*}, rank=0)
quantization_param({ew_add*}, precision_mode=a16_w16)
"""
COMPILE_SCRIPT = """
performance_param(compiler_optimization_level=0)
resources_param(strategy=greedy, max_compute_utilization=0.8, max_control_utilization=0.85, max_memory_utilization=0.8)
"""
SCRIPTS = {
    "v1": BASE_SCRIPT,             # the Model Zoo's BERT recipe: 8 bit, residual adds in 16 bit
    "v2": BASE_SCRIPT + """
quantization_param({layer_normalization*}, precision_mode=a16_w16)
quantization_param({normalization*}, precision_mode=a16_w16)
quantization_param({mul_and_add*}, precision_mode=a16_w16)
""",
}


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


# ==================================================================== export (onnx, onnxslim, onnxruntime)
def cmd_export(a):
    import onnx
    import onnxruntime as ort
    import onnxslim
    from onnx import TensorProto, helper, numpy_helper

    src, out = Path(a.sherpa), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    m = onnx.load(str(src / "model.onnx"))
    inits = {i.name: i for i in m.graph.initializer}
    meta = {p.key: p.value for p in m.metadata_props}
    np.savez(out / HOST_FILE, embed=numpy_helper.to_array(inits[EMBED]), ctc_w=numpy_helper.to_array(inits[CTC_W]),
             ctc_b=numpy_helper.to_array(inits[CTC_B]), neg_mean=np.array(meta["neg_mean"].split(","), np.float32),
             inv_std=np.array(meta["inv_stddev"].split(","), np.float32))
    (out / "tokens.txt").write_bytes((src / "tokens.txt").read_bytes())
    _write_pinyin(src / "tokens.txt", out / "pinyin.json")
    log("host files written")

    len_type = next(i for i in m.graph.input if i.name == "x_length").type.tensor_type.elem_type
    known = {v.name for v in m.graph.value_info}
    for name, et, shape in ((IN_FEATS, TensorProto.FLOAT, ["N", "T", 560]), (IN_LEN, len_type, ["N"]),
                            (OUT_ENC, TensorProto.FLOAT, ["N", "T", 512])):
        if name not in known:
            m.graph.value_info.append(helper.make_tensor_value_info(name, et, shape))
    sub = onnx.utils.Extractor(m).extract_model([IN_FEATS, IN_LEN], [OUT_ENC])
    for old, new in ((IN_FEATS, "feats"), (IN_LEN, "len"), (OUT_ENC, "enc")):
        for n in sub.graph.node:
            n.input[:] = [new if x == old else x for x in n.input]
            n.output[:] = [new if x == old else x for x in n.output]
        for vi in list(sub.graph.input) + list(sub.graph.output):
            if vi.name == old:
                vi.name = new
    del sub.metadata_props[:]
    dyn = out / "SenseVoiceSmall_encoder_dyn.onnx"
    onnx.save(sub, str(dyn))

    f = onnx.ModelProto()
    f.CopyFrom(sub)
    len_vi = next(i for i in f.graph.input if i.name == "len")
    np_dtype = helper.tensor_dtype_to_np_dtype(len_vi.type.tensor_type.elem_type)
    f.graph.input.remove(len_vi)
    f.graph.initializer.append(numpy_helper.from_array(np.array([T], np_dtype), "len"))
    for vi in (next(i for i in f.graph.input if i.name == "feats"), f.graph.output[0]):
        d = vi.type.tensor_type.shape.dim
        for k, v in ((0, 1), (1, T)):
            d[k].ClearField("dim_param")
            d[k].dim_value = v
    del f.graph.value_info[:]
    s = onnxslim.slim(f, skip_fusion_patterns=["FusionGemm"])
    consts = {i.name: numpy_helper.to_array(i) for i in s.graph.initializer}
    for n in s.graph.node:
        if n.op_type == "Constant":
            for at in n.attribute:
                if at.name == "value":
                    consts[n.output[0]] = numpy_helper.to_array(at.t)
    replace = {}
    for n in s.graph.node:
        if n.op_type == "Where" and n.input[0] in consts:
            c = consts[n.input[0]]
            if c.all() or not c.any():
                replace[n.output[0]] = n.input[1] if c.all() else n.input[2]
    left = [n for n in s.graph.node if n.op_type == "Where" and n.output[0] not in replace]
    if left:
        raise SystemExit(f"{len(left)} Where nodes are not constant: the length did not fold")

    def resolve(x):
        while x in replace:
            x = replace[x]
        return x

    keep = [n for n in s.graph.node if n.output[0] not in replace]
    for n in keep:
        n.input[:] = [resolve(x) for x in n.input]
    del s.graph.node[:]
    s.graph.node.extend(keep)
    s = onnxslim.slim(s, skip_fusion_patterns=["FusionGemm"])
    onnx.save(s, str(out / ONNX_FILE))
    log(f"{ONNX_FILE}: {len(replace)} masks removed, nodes {Counter(n.op_type for n in s.graph.node).most_common()}")

    x = np.random.default_rng(0).standard_normal((1, T, 560)).astype(np.float32)
    so = ort.SessionOptions()
    so.log_severity_level = 3
    d = ort.InferenceSession(str(dyn), so, providers=["CPUExecutionProvider"])
    ref = d.run(["enc"], {"feats": x, "len": np.array([T], np_dtype)})[0]
    got = ort.InferenceSession(str(out / ONNX_FILE), so, providers=["CPUExecutionProvider"]).run(["enc"], {"feats": x})[0]
    diff = float(np.abs(ref - got).max())
    log(f"fixed vs dynamic encoder: max abs diff {diff:.2e} (output scale {float(np.abs(ref).max()):.1f})")
    if diff > 1e-3:
        raise SystemExit("the fixed-length encoder does not match")


def _write_pinyin(tokens: Path, out: Path) -> None:
    """pinyin.json for sensevoice.SiteWords: the toneless readings of every Chinese character the model can write,
    and of its Traditional form (OpenCC s2twp, as SayGuard converts the text), joined with "|"."""
    try:
        from opencc import OpenCC
        from pypinyin import Style, pinyin
    except ImportError as e:
        log(f"pinyin.json not written ({e}); the site's words will not correct the text")
        return
    cc = OpenCC("s2twp")
    cjk = lambda ch: "一" <= ch <= "鿿" or "㐀" <= ch <= "䶿"     # noqa: E731
    chars = set()
    for line in tokens.read_text(encoding="utf-8").splitlines():
        for ch in line.rpartition(" ")[0]:
            if cjk(ch):
                chars.add(ch)
                chars.update(t for t in cc.convert(ch) if cjk(t))
    table = {}
    for ch in sorted(chars):
        r = sorted({p for p in pinyin(ch, style=Style.NORMAL, heteronym=True)[0] if p.isascii() and p.isalpha()})
        if r:
            table[ch] = "|".join(r)
    out.write_text(json.dumps(table, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"pinyin.json: {len(table)} characters")


# ==================================================================== data (numpy, wave)
def _read_wav(path) -> np.ndarray:
    import wave
    with wave.open(str(path)) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise SystemExit(f"{path}: need 16 kHz mono 16-bit")
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def _clips(root: Path, split: str, sentences: dict) -> list[dict]:
    out = []
    for p in sorted((root / split).glob("*.wav")):
        i, voice, rate = p.stem.split("_")
        out.append({"path": str(p), "split": split, "lang": split.split("_")[1], "text": sentences[split][int(i) - 1],
                    "voice": voice, "rate": int(rate), "id": f"{split}/{p.stem}"})
    return out


def cmd_data(a):
    from sayguard.sensevoice import SenseVoiceText
    rng = np.random.default_rng(20261204)
    txt = SenseVoiceText(str(Path(a.host) / HOST_FILE), str(Path(a.host) / "tokens.txt"))
    sentences = json.loads(Path(a.sentences).read_text(encoding="utf-8"))
    clips_dir, out = Path(a.clips), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    def pink(n):
        f = np.fft.rfft(rng.standard_normal(n))
        f /= np.sqrt(np.maximum(np.arange(len(f)), 1))
        p = np.fft.irfft(f, n)
        return (p / (np.sqrt(np.mean(p ** 2)) + 1e-12)).astype(np.float32)

    def make(wav, lang, snr=None):
        w = wav
        if snr is not None:
            w = np.concatenate([wav, np.zeros(160000, np.float32)])[:160000]
            w = np.clip(w + pink(len(w)) * np.sqrt((np.mean(wav ** 2) + 1e-12) / 10 ** (snr / 10)), -1, 1)
        feats, valid = txt.window(w)
        if snr is not None:
            valid = txt.window(wav)[1]
        return np.concatenate([txt.prompt(lang), feats])[None], valid      # [1, 171, 560]

    cal = _clips(clips_dir, "calib_zh", sentences) + _clips(clips_dir, "calib_en", sentences)
    calib = []
    for k, i in enumerate(rng.permutation(len(cal))[:250]):
        c = cal[i]
        snr = float(rng.uniform(15, 30)) if k % 4 in (1, 2) else None
        calib.append(make(_read_wav(c["path"]), c["lang"] if k % 2 == 0 else "auto", snr)[0])
    for k in range(6):
        wav = np.zeros(8000, np.float32) if k < 2 else pink(48000) * 0.01 * k
        calib.append(make(wav, ["zh", "en", "auto"][k % 3])[0])
    np.save(out / "calib.npy", np.stack(calib).astype(np.float16))
    feats, nvalid, meta = [], [], []
    for c in [c for c in cal if c["rate"] == 100]:
        x, n = make(_read_wav(c["path"]), c["lang"])
        feats.append(x); nvalid.append(n); meta.append({**c, "set": "dev", "prompt": c["lang"]})
    for c in _clips(clips_dir, "eval_zh", sentences) + _clips(clips_dir, "eval_en", sentences):
        wav = _read_wav(c["path"])
        for prompt in (c["lang"], "auto"):
            x, n = make(wav, prompt)
            feats.append(x); nvalid.append(n); meta.append({**c, "set": "test", "prompt": prompt})
    np.savez(out / "evalset.npz", feats=np.stack(feats).astype(np.float16), nvalid=np.array(nvalid),
             meta=np.array(json.dumps(meta, ensure_ascii=False)))
    log(f"calib {len(calib)}, eval {len(meta)} (dev {sum(m['set'] == 'dev' for m in meta)})")


# ==================================================================== DFC stages (Linux, hailo_sdk_client)
def cmd_parse(a):
    from hailo_sdk_client import ClientRunner
    r = ClientRunner(hw_arch="hailo10h")
    r.translate_onnx_model(a.onnx, "sensevoice", start_node_names=["feats"], end_node_names=["enc"],
                           net_input_shapes={"feats": [1, T, 560]})
    r.save_har(str(Path(a.work) / "sv_parsed.har"))
    log("parsed")


def cmd_optimize(a):
    from hailo_sdk_client import ClientRunner
    w = Path(a.work)
    r = ClientRunner(har=str(w / "sv_parsed.har"))
    r.load_model_script(SCRIPTS[a.variant])
    r.optimize(np.load(w / "calib.npy").astype(np.float32))
    import gc

    import tensorflow as tf
    tf.keras.backend.clear_session()        # the optimize graphs are not needed to write the HAR (see the docstring)
    gc.collect()
    r.save_har(str(w / f"sv_opt_{a.variant}.har"))
    log("optimized", a.variant)


def cmd_emulate(a):
    from hailo_sdk_client import ClientRunner, InferenceContext
    w = Path(a.work)
    r = ClientRunner(har=str(w / f"sv_opt_{a.variant}.har"))
    x = np.load(w / "evalset.npz")["feats"].astype(np.float32)
    ctxs = {"fp": InferenceContext.SDK_FP_OPTIMIZED, "q": InferenceContext.SDK_QUANTIZED}
    for name in a.which.split(","):          # one context per process keeps the peak down (see the docstring)
        outs = []
        with r.infer_context(ctxs[name]) as ctx:
            for i in range(0, len(x), 30):
                outs.append(np.asarray(r.infer(ctx, x[i:i + 30], batch_size=4)).astype(np.float16))
        y = np.concatenate(outs)
        np.save(w / f"enc_{a.variant}_{name}.npy", y)
        log("emulated", a.variant, name, y.shape)


def cmd_compile(a):
    from hailo_sdk_client import ClientRunner
    w = Path(a.work)
    r = ClientRunner(har=str(w / f"sv_opt_{a.variant}.har"))
    # append mode is refused on a quantized model, so load its stored script again with the compile lines after it
    cur = r.model_script() if callable(r.model_script) else r.model_script
    r.load_model_script(str(cur).rstrip() + chr(10) + COMPILE_SCRIPT)
    hef = r.compile()
    (w / HEF_FILE).write_bytes(hef)
    r.save_har(str(w / f"sv_compiled_{a.variant}.har"))
    log(f"compiled {a.variant}: {len(hef) / 1e6:.1f} MB")


def cmd_score(a):
    from opencc import OpenCC

    from sayguard.sensevoice import ROWS, SenseVoiceText
    cc = OpenCC("s2twp")
    w = Path(a.work)
    ev = np.load(w / "evalset.npz")
    meta, nvalid = json.loads(str(ev["meta"])), ev["nvalid"]
    txt = SenseVoiceText(str(Path(a.host) / HOST_FILE), str(Path(a.host) / "tokens.txt"))
    for f in a.files:
        enc = np.load(w / f).astype(np.float32).reshape(len(meta), ROWS, -1)
        for s in ("dev", "test"):
            for lang in ("zh", "en"):
                idx = [i for i, m in enumerate(meta) if m["set"] == s and m["lang"] == lang]
                hyps = [cc.convert(txt.decode(enc[i], int(nvalid[i]))[0]) for i in idx]
                refs = [meta[i]["text"] for i in idx]
                log(f"{f} {s} {lang} n={len(idx)} CER {_cer(hyps, refs):.4f}")


def _norm(s: str) -> str:
    import re
    s = s.lower()
    for k, v in (("three", "3"), ("five", "5"), ("ten", "10"), ("p.m.", "pm"), ("a.m.", "am")):
        s = s.replace(k, v)
    return re.sub(r"[\s\W_]+", "", s)


def _cer(hyps, refs) -> float:
    def ed(x, y):
        prev = list(range(len(y) + 1))
        for i, cx in enumerate(x, 1):
            cur = [i]
            for j, cy in enumerate(y, 1):
                cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (cx != cy)))
            prev = cur
        return prev[-1]
    return sum(ed(_norm(h), _norm(r)) for h, r in zip(hyps, refs)) / max(1, sum(len(_norm(r)) for r in refs))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export"); e.add_argument("--sherpa", required=True); e.add_argument("--out", required=True)
    d = sub.add_parser("data")
    for k in ("--clips", "--sentences", "--host", "--out"):
        d.add_argument(k, required=True)
    pa = sub.add_parser("parse"); pa.add_argument("--onnx", required=True); pa.add_argument("--work", required=True)
    for name in ("optimize", "emulate", "compile"):
        q = sub.add_parser(name)
        q.add_argument("--work", required=True)
        q.add_argument("--variant", default="v1", choices=sorted(SCRIPTS))
        if name == "emulate":
            q.add_argument("--which", default="fp", help="fp, q or fp,q (q needs over 28 GB)")
    sc = sub.add_parser("score"); sc.add_argument("--work", required=True); sc.add_argument("--host", required=True)
    sc.add_argument("--files", nargs="+", required=True)
    a = p.parse_args()
    {"export": cmd_export, "data": cmd_data, "parse": cmd_parse, "optimize": cmd_optimize, "emulate": cmd_emulate,
     "compile": cmd_compile, "score": cmd_score}[a.cmd](a)


if __name__ == "__main__":
    main()
