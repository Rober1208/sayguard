"""Alert verifier: probe math, backend selection, and the worker's verdict bookkeeping.
No model is loaded: the worker runs against a fake backend, and clip_hailo against a stand-in for
hailo_platform (no chip, no wheel)."""
from __future__ import annotations

import subprocess
import sys
import textwrap
import time
import types
from pathlib import Path

import numpy as np
import pytest

from sayguard import chip_session
from sayguard.types import Event
from sayguard.verify import (ClipHailoBackend, ClipProbeBackend, LinearProbe, Verifier, VlmBackend, clip_pixels,
                             make_backend, parse_yes_no)

ROOT = Path(__file__).resolve().parents[1]


def ident(p):
    return p


def test_parse_yes_no():
    assert parse_yes_no("Yes.") is True
    assert parse_yes_no(" no, the person") is False
    assert parse_yes_no("是的") is True
    assert parse_yes_no("沒有") is False
    assert parse_yes_no("maybe") is None


def test_probe_uses_unit_features_and_scale():
    W = np.zeros((2, 4), np.float32)
    W[1, 0] = 1.0                       # class 1 (wearing) reads feature 0
    probe = LinearProbe(W, np.zeros(2), scale=10.0)
    f = np.array([[3.0, 0, 0, 0], [0, 5.0, 0, 0]])
    p = probe.prob_wearing(f)
    # unit(f) @ W.T * 10 -> logits (0, 10) and (0, 0): magnitude of the raw feature must not matter
    assert p[0] == pytest.approx(1 / (1 + np.exp(-10)), rel=1e-5)
    assert p[1] == pytest.approx(0.5)
    assert np.allclose(probe.prob_wearing(f * 100), p)


def test_probe_roundtrip(tmp_path):
    rng = np.random.default_rng(0)
    probe = LinearProbe(rng.normal(size=(2, 512)), rng.normal(size=2), 10.0)
    path = tmp_path / "probe.npz"
    probe.save(path, val_accuracy=np.float32(0.9))
    again = LinearProbe.load(path)
    x = rng.normal(size=(5, 512))
    assert np.allclose(probe.prob_wearing(x), again.prob_wearing(x))


def test_make_backend_selection():
    assert isinstance(make_backend({"backend": "clip_probe"}, ident), ClipProbeBackend)
    assert isinstance(make_backend({"backend": "vlm", "vlm_model": "m"}, ident), VlmBackend)
    assert isinstance(make_backend({}, ident), ClipProbeBackend)
    # a config written before the probe existed: `vlm: {model: ...}` keeps meaning the VLM
    old = make_backend({"enabled": True, "model": "qwen"}, ident)
    assert isinstance(old, VlmBackend) and old.model_dir == "qwen"
    hb = make_backend({"backend": "clip_hailo", "hef": "c.hef", "probe": "p.npz"}, ident)
    assert isinstance(hb, ClipHailoBackend) and (hb.hef_path, hb.probe_path) == ("c.hef", "p.npz")
    dflt = make_backend({"backend": "clip_hailo"}, lambda p: p.replace("@work", "W"))
    assert (dflt.hef_path, dflt.probe_path) == ("W/models/clip_vit_b_32.hef", "W/models/helmet_probe.npz")
    with pytest.raises(ValueError):
        make_backend({"backend": "gpt"}, ident)


class FakeBackend:
    label = "Fake"
    device = "cpu"

    def __init__(self, answers, fail=False):
        self.answers, self.fail, self.loads = list(answers), fail, 0

    def load(self):
        self.loads += 1
        if self.fail:
            raise FileNotFoundError("no weights")

    def judge(self, crop):
        return self.answers.pop(0), "p=0.9"

    def unload(self):
        pass


class Store:
    def __init__(self):
        self.marks = {}

    def set_verified(self, eid, verified, note):
        self.marks[eid] = (verified, note)


def ev(i, rule_type="no_helmet"):
    return Event(id=f"e{i}", ts=0.0, cam_id="cam01", cam_name="Gate", zone="entrance", rule_id="r",
                 rule_name="r", rule_type=rule_type, severity="high", message="m")


def run(v, jobs, n):
    v.start()
    for e, crop in jobs:
        v.submit(e, crop)
    t0 = time.time()
    while len(v.store.marks) < n and time.time() - t0 < 5:
        time.sleep(0.01)
    v.stop()


def test_worker_verdicts():
    store = Store()
    crop = np.zeros((32, 32, 3), np.uint8)
    v = Verifier(FakeBackend([False, True, None]), store)
    run(v, [(ev(1), crop), (ev(2), crop), (ev(3), crop), (ev(4, "zone"), crop), (ev(5), np.zeros((4, 4, 3)))], 5)
    m = store.marks
    assert m["e1"][0] is True and "confirmed" in m["e1"][1]          # bare head -> violation confirmed
    assert m["e2"][0] is False and "false alarm" in m["e2"][1]       # wearing -> filtered
    assert m["e3"][0] is None and "unclear" in m["e3"][1]
    assert m["e4"] == (None, "not checked")                          # only hard-hat alerts
    assert m["e5"][0] is None and "no usable crop" in m["e5"][1]
    s = v.status()
    assert (s["checked"], s["confirmed"], s["false_alarms"], s["backend"]) == (3, 1, 1, "Fake")


def test_worker_unavailable_backend_leaves_alerts_unchecked():
    store = Store()
    fb = FakeBackend([], fail=True)
    v = Verifier(fb, store)
    run(v, [(ev(1), np.zeros((32, 32, 3), np.uint8)), (ev(2), np.zeros((32, 32, 3), np.uint8))], 2)
    assert all(verdict is None and "skipped" in note for verdict, note in store.marks.values())
    assert v.status()["state"] == "unavailable"
    assert fb.loads == 1                     # no reload storm: retries wait RETRY_S


def test_disabled_verifier_marks_without_loading():
    store = Store()
    fb = FakeBackend([])
    v = Verifier(fb, store, enabled=False)
    v.submit(ev(1), np.zeros((32, 32, 3), np.uint8))
    assert store.marks["e1"] == (None, "Fake disabled") and fb.loads == 0


# ------------------------------------------------------------------------ clip_hailo
def test_clip_pixels_is_clips_resize_and_center_crop():
    # a wide crop: the shorter side (50) becomes 224, the longer int(224 * 100 / 50) = 448, then the middle 224
    wide = np.zeros((50, 100, 3), np.uint8)
    wide[:, :25] = (255, 0, 0)          # BGR blue on the left quarter: cut away by the center crop
    wide[:, 25:75] = (0, 0, 255)        # BGR red in the middle half
    px = clip_pixels(wide)
    assert px.shape == (224, 224, 3) and px.dtype == np.uint8 and px.flags["C_CONTIGUOUS"]
    assert px.flags["WRITEABLE"]                         # HailoRT's set_buffer refuses a read-only array
    assert (px[:, 8:-8] == (255, 0, 0)).all()          # RGB red: channels swapped, the middle kept
    # a tall crop: the crop is taken from the middle rows
    tall = np.zeros((300, 150, 3), np.uint8)
    tall[75:225] = 200
    assert (clip_pixels(tall)[8:-8] == 200).all()
    # already 224x224: no resize, the pixels come through as they are (BGR -> RGB)
    sq = np.random.default_rng(0).integers(0, 256, (224, 224, 3), dtype=np.uint8)
    assert np.array_equal(clip_pixels(sq), sq[:, :, ::-1])


def _pattern(h: int, w: int) -> np.ndarray:
    """A busy BGR picture made of arithmetic only (no random stream that could change between numpy versions)."""
    y, x = np.mgrid[0:h, 0:w]
    return np.stack([((x * 37 + y * 91 + c * 53) ^ (x * y)) % 256 for c in range(3)], -1).astype(np.uint8)


# sha256 (first 16 hex) of clip.clip._transform(224)'s Resize + CenterCrop + convert("RGB") on _pattern(h, w) given
# as RGB, worked out once with the real CLIP package (tests do not import torch).  These sizes catch OpenCV's
# INTER_CUBIC, Pillow's BILINEAR, a crop offset one pixel off and round() for the longer side.
_CLIP_GOLDEN = {(50, 100): "001ca1cb551d40a6", (300, 150): "4f0cf4bdea786ffd", (57, 100): "20976e6a0d8e2d4b",
                (100, 57): "f9e91dee4a1e029d", (31, 45): "bf48b6313f71e459", (225, 500): "d34f8cf9ab2f812a",
                (480, 271): "e0b6e0c9a2297b8a"}


@pytest.mark.parametrize("hw", list(_CLIP_GOLDEN))
def test_clip_pixels_match_clips_own_preprocess(hw):
    import hashlib

    px = clip_pixels(_pattern(*hw))
    assert hashlib.sha256(np.ascontiguousarray(px).tobytes()).hexdigest()[:16] == _CLIP_GOLDEN[hw]


class ClipChip:
    """Plays the UGen300 with the CLIP HEF: records what the backend does, writes a 512-d feature per run."""

    def __init__(self):
        self.calls: list[str] = []
        self.inputs: list[np.ndarray] = []
        self.timeouts: list[int] = []
        self.batch = None
        self.out_format = None
        self.open_error: Exception | None = None
        self.run_error: Exception | None = None
        self.writes = True                    # False: a job that "succeeds" without writing the output
        self.input_shape = (224, 224, 3)
        self.feature = np.zeros(512, np.float32)
        self.feature[0] = 3.0                 # read by the probe below as "wearing"
        self.on_create = None


@pytest.fixture
def clip_chip(monkeypatch, tmp_path):
    c = ClipChip()

    def checked(x):
        # as HailoRT 5.3.2 on the chip: "ValueError: array is not writeable" for a read-only buffer
        if not (x.flags["WRITEABLE"] and x.flags["C_CONTIGUOUS"]):
            raise ValueError("array is not writeable")
        return x

    class Bindings:
        def __init__(self):
            self.inp = self.out = None

        def input(self):
            return types.SimpleNamespace(set_buffer=lambda x: setattr(self, "inp", checked(x)))

        def output(self):
            return types.SimpleNamespace(set_buffer=lambda x: setattr(self, "out", checked(x)))

    class Configured:
        def create_bindings(self):
            return Bindings()

        def run(self, bindings, timeout):
            c.calls.append("run")
            c.timeouts.append(timeout)
            if c.run_error:
                raise c.run_error
            for b in bindings:
                c.inputs.append(np.array(b.inp))
                if c.writes:
                    b.out[...] = c.feature.reshape(b.out.shape)

        def __exit__(self, *a):
            c.calls.append("configured_exit")

    class Model:
        def input(self):
            return types.SimpleNamespace(shape=c.input_shape)

        def output(self):
            return types.SimpleNamespace(shape=(1, 1, 512), set_format_type=lambda f: setattr(c, "out_format", f))

        def set_batch_size(self, n):
            c.batch = n

        def configure(self):
            return Configured()

    class VDevice:
        def __init__(self, params):
            if c.open_error:
                raise c.open_error
            c.calls.append("open")

        @staticmethod
        def create_params():
            return types.SimpleNamespace()

        def create_infer_model(self, path):
            c.calls.append("create")
            if c.on_create:
                c.on_create()
            return Model()

        def release(self):
            c.calls.append("release")

    mod = types.SimpleNamespace(VDevice=VDevice, FormatType=types.SimpleNamespace(FLOAT32="f32"),
                                HailoSchedulingAlgorithm=types.SimpleNamespace(ROUND_ROBIN=1))
    monkeypatch.setitem(sys.modules, "hailo_platform", mod)
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 0.0)
    monkeypatch.setenv("SAYGUARD_CHIP_LOCK", str(tmp_path / "chip.lock"))
    monkeypatch.delenv("SAYGUARD_CHIP_HELD", raising=False)
    c.hef = tmp_path / "clip_vit_b_32.hef"
    c.hef.write_bytes(b"x")
    c.probe = tmp_path / "probe.npz"
    W = np.zeros((2, 512), np.float32)
    W[1, 0] = 1.0                             # class 1 (wearing) reads feature 0
    LinearProbe(W, np.zeros(2), 10.0).save(c.probe)
    return c


def clip_backend(c) -> ClipHailoBackend:
    return make_backend({"backend": "clip_hailo", "hef": str(c.hef), "probe": str(c.probe)}, ident)


CROP = np.zeros((96, 64, 3), np.uint8)


def test_clip_hailo_runs_the_crop_through_a_fake_session(clip_chip):
    b = clip_backend(clip_chip)
    b.load()
    assert b.device == "hailo" and sorted(h.user for h in chip_session._session._handles) == ["verifier"]
    wearing, detail = b.judge(CROP)
    assert wearing is True and detail == "p(hard hat)=1.00"       # unit feature 0 * scale 10 -> p = 1 - 4.5e-5
    assert clip_chip.batch == 1 and clip_chip.out_format == "f32" and clip_chip.timeouts == [10000]
    sent = clip_chip.inputs[0]
    assert sent.dtype == np.uint8 and sent.shape == (224, 224, 3) and np.array_equal(sent, clip_pixels(CROP))
    clip_chip.feature = -clip_chip.feature        # the other direction: bare head
    assert b.judge(CROP)[0] is False
    assert b.status() == {"code": "ok", "error": None, "retry_in_s": None}
    b.close()
    assert clip_chip.calls == ["open", "create", "run", "run", "configured_exit", "release"]
    with pytest.raises(RuntimeError):
        b.load()                                  # closed for good: a late load does not open the chip again


def test_clip_hailo_encoder_alone_embeds_crops_for_training(clip_chip):
    """scripts/train_probe.py --backend hailo: the encoder without a head, one chip run per crop as judge()."""
    b = ClipHailoBackend(str(clip_chip.hef), str(clip_chip.hef.parent / "no_head_yet.npz"))
    b.load_encoder()
    f = b.embed(c for c in (CROP, CROP[:, :48]))
    assert f.shape == (2, 512) and np.array_equal(f[0], clip_chip.feature)
    assert np.array_equal(clip_chip.inputs[1], clip_pixels(CROP[:, :48]))
    assert b.embed([]).shape == (0, 512)
    with pytest.raises(RuntimeError):
        b.judge(CROP)                             # no head: judge() needs load()
    b.close()
    assert clip_chip.calls == ["open", "create", "run", "run", "configured_exit", "release"]
    with pytest.raises(RuntimeError):
        b.load_encoder()


def test_verifier_with_clip_hailo_marks_alerts_and_stop_lets_go_of_the_chip(clip_chip):
    store = Store()
    v = Verifier(clip_backend(clip_chip), store)
    run(v, [(ev(1), CROP), (ev(2), CROP)], 2)
    assert all(verdict is False and "false alarm" in note for verdict, note in store.marks.values())
    s = v.status()
    assert (s["code"], s["ok"], s["checked"], s["false_alarms"]) == ("ok", True, 2, 2)
    assert clip_chip.calls[-2:] == ["configured_exit", "release"]     # stop() closed the handle: chip released
    assert s["device"] is None                                        # ... and the backend is unloaded


def test_clip_hailo_without_the_chip_leaves_alerts_unchecked_then_recovers(clip_chip):
    clip_chip.open_error = RuntimeError("libhailort failed with error: 74 (HAILO_OUT_OF_PHYSICAL_DEVICES)")
    store = Store()
    v = Verifier(clip_backend(clip_chip), store)
    v.start()
    try:
        v.submit(ev(1), CROP)
        t0 = time.time()
        while "e1" not in store.marks and time.time() - t0 < 5:
            time.sleep(0.01)
        assert store.marks["e1"] == (None, "CLIP probe (UGen300) skipped: UGen300 unplugged")
        s = v.status()
        assert (s["state"], s["code"], s["ok"]) == ("ready", "unplugged", False)
        assert "HAILO_OUT_OF_PHYSICAL_DEVICES" in s["error"] and s["retry_in_s"] == 0
        clip_chip.open_error = None               # plugged back in: the next alert opens the chip again
        v.submit(ev(2), CROP)
        while "e2" not in store.marks and time.time() - t0 < 5:
            time.sleep(0.01)
        assert store.marks["e2"][0] is False
        assert v.status()["code"] == "ok"
    finally:
        v.stop()


def test_clip_hailo_job_that_writes_nothing_is_a_chip_failure(clip_chip):
    clip_chip.writes = False
    store = Store()
    v = Verifier(clip_backend(clip_chip), store)
    run(v, [(ev(1), CROP)], 1)
    assert store.marks["e1"] == (None, "CLIP probe (UGen300) error: RuntimeError")      # not a verdict from NaN
    assert v.status()["checked"] == 0
    assert "release" in clip_chip.calls           # reported to the session, which let go of the chip to reopen it


def test_clip_hailo_missing_files_and_wrong_hef(clip_chip, tmp_path):
    store = Store()
    v = Verifier(make_backend({"backend": "clip_hailo", "hef": str(tmp_path / "nope.hef"),
                               "probe": str(clip_chip.probe)}, ident), store)
    run(v, [(ev(1), CROP)], 1)
    assert store.marks["e1"][0] is None and "skipped" in store.marks["e1"][1]
    s = v.status()
    assert (s["state"], s["code"]) == ("unavailable", "no_model") and "nope.hef" in s["error"]
    assert "open" not in clip_chip.calls          # nothing was opened for a HEF that is not there
    # a HEF that is not the CLIP encoder (the helmet detector's, say) is refused, not fed crops
    clip_chip.input_shape = (640, 640, 3)
    b = clip_backend(clip_chip)
    b.load()
    with pytest.raises(chip_session.ChipUnavailable) as e:
        b.judge(CROP)
    assert e.value.code == "error" and "expected (224, 224, 3)" in e.value.message
    assert b.status()["code"] == "error"
    b.close()


def test_clip_hailo_stop_while_the_chip_is_opening_closes_the_handle(clip_chip):
    b = clip_backend(clip_chip)
    clip_chip.on_create = b.close                 # stop() lands while the HEF is loading
    with pytest.raises(RuntimeError, match="stopped"):
        b.load()
    assert b._handle is None and clip_chip.calls[-1] == "release"
    # tests/conftest.py fails the test if a handle were left open


def test_clip_hailo_needs_no_torch(tmp_path):
    """A clean interpreter: import, build, load and judge with clip_hailo (on a stand-in for hailo_platform),
    with torch, torchvision, clip and transformers blocked, so an import of any of them would fail and be
    recorded even where they are installed."""
    script = textwrap.dedent(f"""
        import sys, types
        import numpy as np
        tried = []
        class Block:
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in ("torch", "torchvision", "clip", "transformers"):
                    tried.append(name)
                    raise ImportError("blocked " + name)
        sys.meta_path.insert(0, Block())

        class Configured:
            def create_bindings(self):
                ns = types.SimpleNamespace
                b = ns(out=None)
                b.input = lambda: ns(set_buffer=lambda x: None)
                b.output = lambda: ns(set_buffer=lambda x: setattr(b, "out", x))
                return b
            def run(self, bindings, timeout):
                for b in bindings:
                    b.out[...] = 1.0
            def __exit__(self, *a):
                pass
        class Model:
            input = lambda self: types.SimpleNamespace(shape=(224, 224, 3))
            output = lambda self: types.SimpleNamespace(shape=(512,), set_format_type=lambda f: None)
            set_batch_size = lambda self, n: None
            configure = lambda self: Configured()
        class VDevice:
            def __init__(self, params): pass
            create_params = staticmethod(lambda: types.SimpleNamespace())
            create_infer_model = lambda self, path: Model()
            release = lambda self: None
        sys.modules["hailo_platform"] = types.SimpleNamespace(
            VDevice=VDevice, FormatType=types.SimpleNamespace(FLOAT32=1),
            HailoSchedulingAlgorithm=types.SimpleNamespace(ROUND_ROBIN=1))

        from sayguard.verify import LinearProbe, make_backend
        LinearProbe(np.ones((2, 512)), np.zeros(2)).save(r"{tmp_path / 'p.npz'}")
        open(r"{tmp_path / 'c.hef'}", "wb").write(b"x")
        b = make_backend({{"backend": "clip_hailo", "hef": r"{tmp_path / 'c.hef'}",
                          "probe": r"{tmp_path / 'p.npz'}"}}, lambda p: p)
        b.load()
        print("verdict", b.judge(np.zeros((40, 30, 3), np.uint8)))
        b.close()
        loaded = sorted(m for m in ("torch", "torchvision", "clip", "transformers") if m in sys.modules)
        print("tried", tried, "loaded", loaded)
        assert not tried and not loaded
    """)
    env = {**__import__("os").environ, "SAYGUARD_CHIP_LOCK": str(tmp_path / "chip.lock")}
    env.pop("SAYGUARD_CHIP_HELD", None)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "verdict (" in r.stdout and "tried [] loaded []" in r.stdout
