"""Spoken rules end to end: the rule sentences are spoken, transcribed by the shipped speech step (sayguard.asr:
make_asr with the config's asr.backend, the site's words passed with each request), parsed by the shipped parser
(Qwen2.5-1.5B + checker) and scored with the same field checks as scripts/eval_rules.py.

The speech is SYNTHETIC: Microsoft neural voices through edge-tts (two Taiwan Mandarin voices, two US
English voices), each sentence in both voices of its language, once clean and once mixed with
synthetic site noise (pink noise, engine hum, random impacts) at 10 dB SNR.  It measures what the
speech step adds to the typed results; it is not a test with real officers on a real site.

The typed sentences are parsed again in the same run, so typed and spoken are compared like for like.
Nothing here is tuned: without --dev the sentence sets are the held-out ones and every setting is the shipped one.

    python scripts/eval_spoken_rules.py           # held-out sets; needs Ollama (qwen2.5:1.5b), ffmpeg, edge-tts
    python scripts/eval_spoken_rules.py --dev     # development sets only, results only under SAYGUARD_WORK
    python scripts/eval_spoken_rules.py --dev --asr-backend hailo --asr-hef PATH   # speech on the UGen300
    python scripts/eval_spoken_rules.py --dev --asr-backend hailo --llm-backend hailo --llm-hef PATH   # both on it

--dev runs only the development sentences (tests/test_parser.py CASES and the "dev" set of
tests/site_rule_sentences.json) and never reads a held-out sentence: those are run once, on the day the captain
sets, never while a backend is being developed. --dev writes its results only to SAYGUARD_WORK/results
(rule_parsing_spoken_dev.json), as --work-only does for the held-out run; docs/results is for the published numbers.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import eval_rules as E  # noqa: E402
from sayguard.asr import DEFAULT_CPU_MODEL, DEFAULT_HEF, SAMPLE_RATE, decode_audio, make_asr  # noqa: E402
from sayguard.config import load_config, resolve, work_dir  # noqa: E402
from sayguard.llm import make_llm  # noqa: E402
from sayguard.rules import parser as P  # noqa: E402
from sayguard.server import site_vocabulary  # noqa: E402

# zh-TW-YunJheNeural (male) returned no audio from the service in Oct 2026, so both Taiwan voices are female
VOICES = {"zh": ["zh-TW-HsiaoChenNeural", "zh-TW-HsiaoYuNeural"], "en": ["en-US-AriaNeural", "en-US-GuyNeural"]}
SNR_DB = 10.0
SENTENCES = ROOT / "tests" / "site_rule_sentences.json"
DOCS_RESULTS = ROOT / "docs" / "results"
SITE_KEYS = ("type", "zones", "object", "threshold", "time_window", "min_duration_s")


def site_noise(n: int, seed: int) -> np.ndarray:
    """Synthetic construction/warehouse noise: pink noise, a slowly varying engine hum and impacts."""
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n)
    f = np.fft.rfftfreq(n, 1 / SAMPLE_RATE)
    pink = np.fft.irfft(np.fft.rfft(white) / np.sqrt(np.maximum(f, 20.0)), n)
    t = np.arange(n) / SAMPLE_RATE
    base = rng.uniform(45, 90)
    hum = sum(np.sin(2 * np.pi * base * k * t + rng.uniform(0, 6.3)) / k for k in range(1, 6))
    hum *= 0.6 + 0.4 * np.sin(2 * np.pi * rng.uniform(0.1, 0.4) * t)
    clank = np.zeros(n)
    for start in rng.integers(0, max(1, n - 4000), size=max(1, n // SAMPLE_RATE)):
        k = np.arange(4000)
        clank[start:start + 4000] += np.exp(-k / 600) * np.sin(2 * np.pi * rng.uniform(800, 2500) * k / SAMPLE_RATE)
    mix = pink / np.std(pink) + 0.7 * hum / np.std(hum) + 0.8 * clank / (np.std(clank) + 1e-9)
    return (mix / np.std(mix)).astype(np.float32)


def with_noise(speech: np.ndarray, seed: int) -> np.ndarray:
    noise = site_noise(len(speech), seed)
    p_s = float(np.mean(speech ** 2)) + 1e-12
    noise *= np.sqrt(p_s / (10 ** (SNR_DB / 10)))
    out = speech + noise
    return (out / max(1.0, float(np.max(np.abs(out))))).astype(np.float32)


def wav_bytes(x: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


async def tts(text: str, voice: str, tries: int = 4) -> bytes:
    """MP3 bytes from the online voice; retried, since the service drops a request now and then."""
    import edge_tts
    for i in range(tries):
        try:
            out = b""
            async for chunk in edge_tts.Communicate(text, voice).stream():
                if chunk["type"] == "audio":
                    out += chunk["data"]
            if out:
                return out
        except edge_tts.exceptions.NoAudioReceived:
            pass
        await asyncio.sleep(2 + 3 * i)
    raise RuntimeError(f"no audio from {voice} after {tries} tries")


def cer(ref: str, hyp: str) -> float:
    """Character error rate after dropping spaces and punctuation, case-insensitive."""
    norm = lambda s: [c for c in s.lower() if c.isalnum()]  # noqa: E731
    r, h = norm(ref), norm(hyp)
    d = list(range(len(h) + 1))
    for i, rc in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, hc in enumerate(h, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (rc != hc))
    return d[len(h)] / max(1, len(r))


def sentence_sets(dev: bool, site_cfg: dict, wh_cfg: dict) -> list[tuple]:
    """[(name, cfg, [(text, expected)], check)]. With dev=True only the development sentences, and no held-out
    sentence is read: neither E.HELDOUT nor the "heldout"/"heldout2" sets of the sentence file are touched."""
    data = json.loads(SENTENCES.read_text(encoding="utf-8"))

    def site_cases(name: str) -> list[tuple]:
        return [(c["text"], {k: c[k] for k in SITE_KEYS}) for c in data[name]]

    if dev:
        import test_parser as T          # tests/ is on the path (eval_rules puts it there)
        return [("hard-hat dev", site_cfg, [(t, e) for t, e in T.CASES if e is not None], E.matches),
                ("warehouse dev", wh_cfg, site_cases("dev"), E.site_matches)]
    return [("hard-hat held-out", site_cfg, E.HELDOUT, E.matches),
            ("warehouse held-out v1", wh_cfg, site_cases("heldout"), E.site_matches),
            ("warehouse held-out v2", wh_cfg, site_cases("heldout2"), E.site_matches)]


def result_dirs(dev: bool, work_only: bool, on_chip: bool = False) -> list[Path]:
    """Where the results go: SAYGUARD_WORK/results always; docs/results only for a full held-out run that was not
    asked to stay in the work folder and ran nothing on the UGen300: the rows hold per-recording times (asr_ms), and
    numbers measured on the chip stay out of the repo (AGENTS.md, section 8.9)."""
    if dev or work_only or on_chip:
        return [work_dir() / "results"]
    return [work_dir() / "results", DOCS_RESULTS]


def with_overrides(cfg: dict, a: argparse.Namespace) -> dict:
    """cfg with the --asr-* and --llm-* options applied to its asr and llm sections (this run only)."""
    for section, pairs in (("asr", (("backend", a.asr_backend), ("hef", a.asr_hef), ("cpu_model", a.asr_cpu_model))),
                           ("llm", (("backend", a.llm_backend), ("hef", a.llm_hef)))):
        over = {k: v for k, v in pairs if v}
        if over:
            cfg = {**cfg, section: {**(cfg.get(section) or {}), **over}}
    return cfg


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--limit", type=int, default=None, help="sentences per set (smoke test)")
    ap.add_argument("--dev", action="store_true",
                    help="development sentences only (never the held-out ones); results only in SAYGUARD_WORK")
    ap.add_argument("--work-only", action="store_true",
                    help="write the results only to SAYGUARD_WORK/results, not to docs/results")
    ap.add_argument("--asr-backend", choices=("transformers", "hailo", "cpu"), help="override asr.backend")
    ap.add_argument("--asr-hef", help="override asr.hef (hailo backend)")
    ap.add_argument("--asr-cpu-model", help="override asr.cpu_model (cpu backend)")
    ap.add_argument("--llm-backend", choices=("ollama", "hailo"), help="override llm.backend")
    ap.add_argument("--llm-hef", help="override llm.hef (hailo backend)")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    a = parse_args(argv)
    site_cfg = with_overrides(load_config(), a)
    wh_cfg = with_overrides(load_config(str(ROOT / "configs" / "warehouse.yaml")), a)
    sets = sentence_sets(a.dev, site_cfg, wh_cfg)
    llm = make_llm(site_cfg, min_timeout_s=120)
    if not llm.available():
        raise SystemExit("LLM not available: start Ollama first (llm.backend ollama), "
                         "or check HailoRT and llm.hef (llm.backend hailo)")
    speech = site_cfg.get("asr") or {}
    backend = str(speech.get("backend") or "transformers").lower()
    model = {"transformers": speech.get("model"), "hailo": speech.get("hef") or DEFAULT_HEF,
             "cpu": speech.get("cpu_model") or DEFAULT_CPU_MODEL}.get(backend)
    out = {"about": __doc__.split("\n\n")[1].replace("\n", " "), "llm": (site_cfg.get("llm") or {}).get("model") or "qwen2.5:1.5b",
           "llm_backend": str((site_cfg.get("llm") or {}).get("backend") or "ollama").lower(),
           "llm_hef": Path(str(resolve(site_cfg["llm"]["hef"]))).name if (site_cfg.get("llm") or {}).get("hef") else None,
           "asr": {"backend": backend, "model": Path(str(resolve(model))).name if model else None},
           "sentences": "dev" if a.dev else "held-out", "voices": VOICES, "noise_snr_db": SNR_DB, "sets": {}}
    for name, cfg, cases, check in sets:
        cases = cases[:a.limit]
        cams = [{"id": c["id"], "name": c["name"], "zone": c["zone"]} for c in cfg["cameras"]]
        E.CAMS[:] = cams
        zones = cfg["zones"]
        stt = make_asr(cfg)
        words = site_vocabulary(cfg)
        score = {"typed": 0}
        n_audio, cers, rows = {}, {}, []
        for k, (text, exp) in enumerate(cases):
            lang = "zh" if P._is_zh(text) else "en"
            typed = P.parse(text, cams, zones, llm=llm).rule
            ok_typed, _ = check(typed.model_dump() if typed else None, exp)
            score["typed"] += ok_typed
            row = {"text": text, "lang": lang, "typed_ok": ok_typed, "spoken": []}
            for v, voice in enumerate(VOICES[lang]):
                clean = decode_audio(asyncio.run(tts(text, voice)), "tts.mp3")
                for cond, audio in (("clean", clean), ("noisy", with_noise(clean, seed=1000 * k + v))):
                    key = f"{cond}"
                    t0 = time.perf_counter()
                    heard = stt.transcribe(wav_bytes(audio), "speech.wav", lang, vocabulary=words)["text"]
                    asr_ms = (time.perf_counter() - t0) * 1000
                    rule = P.parse(heard, cams, zones, llm=llm).rule
                    ok, bad = check(rule.model_dump() if rule else None, exp)
                    score[key] = score.get(key, 0) + ok
                    n_audio[key] = n_audio.get(key, 0) + 1
                    cers.setdefault(key, []).append(cer(text, heard))
                    row["spoken"].append({"voice": voice, "condition": cond, "heard": heard, "ok": ok,
                                          "wrong_fields": bad, "asr_ms": round(asr_ms)})
            rows.append(row)
            print(f"[{name}] {k + 1}/{len(cases)} typed={ok_typed} " +
                  " ".join(f"{s['condition'][0]}{int(s['ok'])}" for s in row["spoken"]), flush=True)
        n = len(cases)
        res = {"sentences": n, "typed_correct": score["typed"], "typed_accuracy": round(score["typed"] / n, 3)}
        for key in n_audio:
            res[f"spoken_{key}"] = {"recordings": n_audio[key], "correct": score[key],
                                    "accuracy": round(score[key] / n_audio[key], 3),
                                    "mean_cer": round(float(np.mean(cers[key])), 3)}
        res["rows"] = rows
        out["sets"][name] = res
        print(name, {k: v for k, v in res.items() if k != "rows"}, flush=True)
    name = "rule_parsing_spoken_dev.json" if a.dev else "rule_parsing_spoken.json"
    on_chip = "hailo" in (backend, out["llm_backend"])
    for d in result_dirs(a.dev, a.work_only, on_chip):
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"wrote {d / name}", flush=True)


if __name__ == "__main__":
    main()
