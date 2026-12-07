"""SenseVoice-Small speech recognition with its encoder on the UGen300 (`asr.backend: hailo_sensevoice`).

Why: the chip's Whisper-Small (Hailo GenAI Model Zoo, HailoRT 5.3) writes the Chinese characters that Whisper's
tokenizer splits into two byte tokens (庫, 戴, 戒, ...) as U+FFFD, so a spoken 「倉庫」 comes out as 「倉�」.
English is fine. SenseVoice-Small (FunAudioLLM, FunASR model license) is a non-autoregressive CTC model whose
tokens are whole characters, so it cannot split one.

Who does what:
  host  audio -> 80 log-mel energies (kaldi fbank: 25 / 10 ms, hamming, dither 0) -> LFR (7 frames every 6)
        -> CMVN, plus the 4 prompt rows (language, emotion, event, text normalisation) taken from the model's
        embedding table
  chip  the 50-layer SAN-M encoder, at a fixed 171 rows (4 prompt rows + 167 LFR frames = 10 s of audio),
        a HEF built with the Hailo Dataflow Compiler (hailo/build_sensevoice.py)
  host  the CTC head (512 x 25055) -> greedy CTC decoding limited to Chinese characters, Latin letters, digits and
        punctuation (the dashboard only speaks Mandarin or English) -> OpenCC to Traditional characters
Up to asr's 30 s of audio runs as 10 s windows, each padded with silence. Only numpy is needed on the host.

Files in `asr.sensevoice_dir` (default @work/models/sensevoice), named after the model as its license asks:
SenseVoiceSmall_encoder.hef, SenseVoiceSmall_host.npz (embed, ctc_w, ctc_b, neg_mean, inv_std) and tokens.txt.
"""
from __future__ import annotations

import contextlib
import logging
import re
from pathlib import Path

import numpy as np

from .asr import DEFAULT_TIMEOUT_S, HailoSpeechToText, check_model_folder

log = logging.getLogger("sayguard.sensevoice")

LOAD_WAIT_S = 60.0     # _chip_quiet: the longest a job already on the chip is waited for (llm.timeout_s is 60 s)


@contextlib.contextmanager
def _chip_quiet(session):
    """No other model's job on the chip while the SenseVoice HEF is loaded.

    On the UGen300 (HailoRT 5.3.2) loading this HEF (70 contexts) while the detector's batches ran hung the chip: the
    detector's job timed out after 10 s and SayGuard stopped (laptop 2, 12/5). Outside SayGuard it was the same:
    loaded while the detector ran, it hung; loaded before the detector started, both ran fine (the detector kept
    going). The session's own _quiet() does this for freeing a model; a load holds `_open_lock`
    but not `_lock`, so `_lock` is taken only for the bookkeeping: new runs wait while `_releasing` is up
    (ChipSession._begin_run), and the runs that are going finish first. That wait is LOAD_WAIT_S, not the
    CLOSE_WAIT_S a fault waits: a reply of the language model is one job of up to llm.timeout_s, and loading next
    to it is the case that hung the chip. A detector batch is far shorter."""
    with session._lock:
        session._releasing += 1
    try:
        with session._lock:
            session._wait_active(LOAD_WAIT_S)
        yield
    finally:
        with session._lock:
            session._releasing -= 1
            session._cond.notify_all()

DEFAULT_DIR = "@work/models/sensevoice"
HEF_NAME = "SenseVoiceSmall_encoder.hef"
HOST_NAME = "SenseVoiceSmall_host.npz"
TOKENS_NAME = "tokens.txt"
PINYIN_NAME = "pinyin.json"      # optional: without it the site's words are not used to correct the text
FILES = ((HEF_NAME,), (HOST_NAME,), (TOKENS_NAME,))

SR = 16000
WINDOW = 10 * SR                 # samples per encoder run
FRAME_LEN, FRAME_SHIFT, NFFT, NUM_MEL = 400, 160, 512, 80
LFR_M, LFR_N = 7, 6
PROMPT_ROWS = 4
LFR_ROWS = 167                   # LFR frames of a 10 s window
ROWS = PROMPT_ROWS + LFR_ROWS    # the encoder's fixed input length
FEAT = NUM_MEL * LFR_M           # 560
LANG_IDS = {"auto": 0, "zh": 3, "en": 4, "yue": 7, "ja": 11, "ko": 12, "nospeech": 13}
EVENT_EMO_IDS = (1, 2)
WITH_ITN = 14
_EPS = float(np.finfo(np.float32).eps)
_CJK_PUNCT = set("，。、？！：；「」『』（）—…·％")
# Text normalisation writes a number without the word-start mark ("after9 PM", "within3 meters"): a space goes back
# after a lowercase word; codes such as W09-3 and Chinese text stay as they are
_NUMBER_AFTER_WORD = re.compile(r"(?<=[a-z]{2})(?=[0-9])")


# ==================================================================== front end (numpy)
def _mel(f):
    return 1127.0 * np.log(1.0 + np.asarray(f, np.float64) / 700.0)


def mel_banks(num_bins: int = NUM_MEL, nfft: int = NFFT, sr: int = SR, low: float = 20.0) -> np.ndarray:
    """Kaldi's MelBanks: triangles on the mel scale over the first nfft/2 FFT bins (the Nyquist bin gets 0)."""
    n = nfft // 2
    mel_low, mel_high = _mel(low), _mel(sr / 2)
    delta = (mel_high - mel_low) / (num_bins + 1)
    mels = _mel((sr / nfft) * np.arange(n))
    w = np.zeros((num_bins, n + 1), np.float64)
    for b in range(num_bins):
        left, center, right = mel_low + b * delta, mel_low + (b + 1) * delta, mel_low + (b + 2) * delta
        tri = np.where(mels <= center, (mels - left) / (center - left), (right - mels) / (right - center))
        w[b, :n] = np.where((mels > left) & (mels < right), tri, 0.0)
    return w


_BANKS_T = mel_banks().T
_HAMMING = 0.54 - 0.46 * np.cos(2 * np.pi * np.arange(FRAME_LEN) / (FRAME_LEN - 1))


def fbank(samples: np.ndarray) -> np.ndarray:
    """Float samples in [-1, 1) at 16 kHz -> (frames, 80) log mel energies, as kaldi computes them for 16-bit
    samples (the model was trained on that scale), with snip_edges: a frame only where 400 samples fit."""
    x = np.asarray(samples, np.float64) * 32768.0
    if len(x) < FRAME_LEN:
        x = np.pad(x, (0, FRAME_LEN - len(x)))
    n = 1 + (len(x) - FRAME_LEN) // FRAME_SHIFT
    idx = np.arange(FRAME_LEN)[None, :] + FRAME_SHIFT * np.arange(n)[:, None]
    fr = x[idx]
    fr = fr - fr.mean(axis=1, keepdims=True)                                   # remove DC offset
    fr = np.concatenate([fr[:, :1] * (1 - 0.97), fr[:, 1:] - 0.97 * fr[:, :-1]], axis=1)   # pre-emphasis
    spec = np.abs(np.fft.rfft(fr * _HAMMING, n=NFFT, axis=1)) ** 2
    return np.log(np.maximum(spec @ _BANKS_T, _EPS)).astype(np.float32)


def lfr(feats: np.ndarray, m: int = LFR_M, n: int = LFR_N) -> np.ndarray:
    """FunASR's low frame rate: (m-1)//2 copies of the first frame in front, ceil(T/n) outputs of m stacked frames,
    the last one padded with the last frame."""
    t = len(feats)
    k = int(np.ceil(t / n))
    x = np.concatenate([np.repeat(feats[:1], (m - 1) // 2, axis=0), feats], axis=0)
    need = (k - 1) * n + m
    if need > len(x):
        x = np.concatenate([x, np.repeat(x[-1:], need - len(x), axis=0)], axis=0)
    idx = np.arange(m)[None, :] + n * np.arange(k)[:, None]
    return x[idx].reshape(k, m * feats.shape[1]).astype(np.float32)


# ==================================================================== text side (numpy)
class SenseVoiceText:
    """The parts of SenseVoice-Small that run on the host: features, prompt rows, the CTC head and decoding."""

    def __init__(self, host_npz: str, tokens_txt: str):
        z = np.load(host_npz)
        self.embed = z["embed"].astype(np.float32)          # (16, 560)
        self.ctc_w = z["ctc_w"].astype(np.float32)          # (512, V)
        self.ctc_b = z["ctc_b"].astype(np.float32)          # (V,)
        self.neg_mean = z["neg_mean"].astype(np.float32)    # (560,)
        self.inv_std = z["inv_std"].astype(np.float32)      # (560,)
        tokens: list[str] = []
        with open(tokens_txt, encoding="utf-8") as f:
            for line in f:
                piece, _, idx = line.rstrip("\r\n").rpartition(" ")
                if int(idx) != len(tokens):
                    raise ValueError(f"{tokens_txt}: token {idx} out of order")
                tokens.append(piece)
        if len(tokens) != self.ctc_w.shape[1]:
            raise ValueError(f"{len(tokens)} tokens for a CTC head of {self.ctc_w.shape[1]}")
        self.tokens = tokens
        self.special = np.array([t.startswith("<|") and t.endswith("|>") for t in tokens])
        self.allowed = np.array([i == 0 or self.special[i] or _zh_en(t) for i, t in enumerate(tokens)])
        self._mask = np.where(self.allowed, 0.0, -1e30).astype(np.float32)

    def window(self, samples: np.ndarray) -> tuple[np.ndarray, int]:
        """Up to 10 s of samples -> (167, 560) normalised LFR features of the window padded with silence, and how
        many of the 167 rows hold the real audio."""
        frames = 1 + (max(len(samples), FRAME_LEN) - FRAME_LEN) // FRAME_SHIFT     # as fbank() counts them
        valid = min(LFR_ROWS, -(-frames // LFR_N))
        w = np.zeros(WINDOW, np.float32)
        w[:min(len(samples), WINDOW)] = samples[:WINDOW]
        x = lfr(fbank(w))[:LFR_ROWS]
        return (x + self.neg_mean) * self.inv_std, valid

    def prompt(self, language: str) -> np.ndarray:
        """The 4 rows the encoder reads first: language, emotion and event queries, with text normalisation."""
        ids = [LANG_IDS[language], *EVENT_EMO_IDS, WITH_ITN]
        return self.embed[ids]

    def decode(self, enc: np.ndarray, valid: int) -> tuple[str, str]:
        """Encoder output (171, 512) -> (text, language token such as "<|zh|>"). Only the prompt rows and the rows
        of real audio are read; tokens outside Chinese / English never win."""
        logits = enc[:PROMPT_ROWS + valid] @ self.ctc_w + self.ctc_b + self._mask
        ids = logits.argmax(axis=-1)
        lang = self.tokens[int(ids[0])]
        out: list[str] = []
        prev = -1
        for i in ids[PROMPT_ROWS:]:
            i = int(i)
            if i != prev and i != 0 and not self.special[i]:
                out.append(self.tokens[i])
            prev = i
        text = "".join(out).replace("▁", " ").strip()
        return _NUMBER_AFTER_WORD.sub(" ", text), lang


def _zh_en(piece: str) -> bool:
    s = piece.replace("▁", "")
    return bool(s) and all(ch.isascii() or "一" <= ch <= "鿿" or "㐀" <= ch <= "䶿"
                           or ch in _CJK_PUNCT for ch in s)


def _join(parts: list[str]) -> str:
    out = ""
    for p in parts:
        if not p:
            continue
        if out and out[-1].isascii() and out[-1].isalnum() and p[0].isascii() and p[0].isalnum():
            out += " "
        out += p
    return out


class SiteWords:
    """Puts the site's own Chinese words (zone names, PPE terms: server.site_vocabulary) back where the text has a
    word that sounds the same. SenseVoice takes no prompt, so 「工作坊」 can come out as 「工作房」 and 「倉庫」 as
    「倉褲」. A word of the text is replaced only when it is as long as the site's word, at most one character differs
    (two in words of four or more), and every differing character shares a toneless reading with the one it replaces
    (pinyin.json, made from pypinyin by hailo/build_sensevoice.py)."""

    def __init__(self, pinyin: dict[str, str]):
        self.pinyin = {ch: frozenset(r.split("|")) for ch, r in pinyin.items()}

    @staticmethod
    def words(vocabulary: str) -> list[str]:
        out = []
        for w in vocabulary.replace("。", "、").replace("，", "、").replace(",", "、").split("、"):
            w = w.strip()
            if len(w) >= 2 and all("一" <= ch <= "鿿" for ch in w):
                out.append(w)
        return sorted(set(out), key=lambda w: (-len(w), w))      # longest first, then a fixed order

    def _sounds_like(self, s: str, w: str) -> bool:
        diff = 0
        for a, b in zip(s, w):
            if a == b:
                continue
            ra, rb = self.pinyin.get(a), self.pinyin.get(b)
            if not ra or not rb or not (ra & rb):
                return False
            diff += 1
        return 0 < diff <= (1 if len(w) <= 3 else 2)

    def correct(self, text: str, vocabulary: str) -> str:
        for w in self.words(vocabulary):
            i = 0
            while i + len(w) <= len(text):
                if self._sounds_like(text[i:i + len(w)], w):
                    text = text[:i] + w + text[i + len(w):]
                    i += len(w)
                else:
                    i += 1
        return text


# ==================================================================== the backend
class HailoSenseVoice(HailoSpeechToText):
    """SenseVoice-Small with the encoder on the process's one VDevice (ChipSession user "asr"); the chip handling,
    status() and close() are HailoSpeechToText's."""

    backend = "hailo_sensevoice"

    def __init__(self, model_dir: str, language: str | None = "zh", vocabulary: dict[str, str] | None = None,
                 group_id: str | None = None, timeout_s: float = DEFAULT_TIMEOUT_S):
        self.model_dir = str(model_dir)
        super().__init__(str(Path(model_dir) / HEF_NAME), language, vocabulary, group_id=group_id,
                         timeout_s=timeout_s)
        self._text: SenseVoiceText | None = None
        self._sites: SiteWords | None = None

    def _load_model(self) -> tuple[str, str]:
        check_model_folder("SenseVoice model", self.model_dir, FILES)
        try:
            import hailo_platform  # noqa: F401
        except ImportError as e:
            raise ImportError(f"hailo_platform is not installed (HailoRT wheel): {e}") from e
        d = Path(self.model_dir)
        self._text = SenseVoiceText(str(d / HOST_NAME), str(d / TOKENS_NAME))
        self._sites = None
        if (d / PINYIN_NAME).is_file():
            import json
            self._sites = SiteWords(json.loads((d / PINYIN_NAME).read_text(encoding="utf-8")))
        self._converter = self._make_converter()
        from .chip_session import get_session
        hef = self.hef
        session = get_session(group_id=self.group_id)

        def build(vdevice):
            from hailo_platform import FormatType
            with _chip_quiet(session):      # loading next to a running detector hangs the chip: see _chip_quiet
                model = vdevice.create_infer_model(hef)
                model.set_batch_size(1)
                model.input().set_format_type(FormatType.FLOAT32)
                model.output().set_format_type(FormatType.FLOAT32)
                if int(np.prod(model.input().shape)) != ROWS * FEAT:
                    raise ValueError(f"{hef}: input {model.input().shape}, expected {ROWS} x {FEAT}")
                return model, model.configure()

        def release(built):
            if built is not None:
                built[1].__exit__(None, None, None)

        self._handle = session.attach("asr", build, release)
        return "hailo", ""

    def _unload(self) -> None:
        super()._unload()
        self._text = None
        self._sites = None

    def _encode(self, x: np.ndarray) -> np.ndarray:
        """(171, 560) -> encoder output (171, 512) on the chip."""
        from .chip_session import ChipRunError, ChipUnavailable
        timeout_ms = int(self.timeout_s * 1000)

        def fn(built):
            model, configured = built
            try:
                b = configured.create_bindings()
                b.input().set_buffer(np.ascontiguousarray(x.reshape(model.input().shape), dtype=np.float32))
                out = np.empty(model.output().shape, dtype=np.float32)
                b.output().set_buffer(out)
                seen: list = []

                def on_done(completion_info) -> None:
                    # HailoRT calls this with the keyword completion_info: any other name raises TypeError on a
                    # HailoRT thread, which aborts the whole process (found on the laptop, 12/5)
                    seen.append(completion_info.exception)

                configured.run_async([b], on_done).wait(timeout_ms)
                if not seen:
                    raise RuntimeError("HailoRT finished the job without reporting how it went")
                if seen[0] is not None:
                    raise seen.pop()
                return out.reshape(ROWS, -1).copy()
            except Exception as e:      # everything in here talks to the chip
                raise ChipRunError(e) from e

        from . import resources
        try:
            return self._handle.run(fn)
        except ChipUnavailable:
            raise
        except Exception as e:
            raise resources.ResourceError(f"speech on the UGen300 failed: {type(e).__name__}: {e}") from None

    def _window_text(self, samples: np.ndarray, language: str) -> tuple[str, str]:
        feats, valid = self._text.window(samples)
        enc = self._encode(np.concatenate([self._text.prompt(language), feats]))
        return self._text.decode(enc, valid)

    def _infer(self, audio: np.ndarray, language: str, vocab: dict[str, str]) -> tuple[str, str | None]:
        audio = np.asarray(audio, np.float32)
        parts: list[str] = []
        detected: str | None = None
        for start in range(0, max(1, len(audio)), WINDOW):
            chunk = audio[start:start + WINDOW]
            if start and len(chunk) < SR // 2:          # a tail under half a second holds no word
                break
            if language == "auto":
                text, tok = self._window_text(chunk, "auto")
                lang = tok.strip("<|>")
                if lang not in ("zh", "en"):            # Cantonese, Japanese, ...: the site speaks Mandarin
                    text, lang = self._window_text(chunk, "zh")[0], "zh"
                detected = detected or lang
            else:
                text = self._window_text(chunk, language)[0]
            parts.append(text)
        text = self._to_traditional(_join(parts))
        if self._sites is not None and (vocab or {}).get("zh"):
            text = self._sites.correct(text, vocab["zh"])
        return text, (language if language != "auto" else detected)
