"""scripts/train_probe.py: the held-out test split is read only with --final-test, and the chip path
(--backend hailo) writes its head and results under @work only, never docs/results.  fit() and the two CLIP
encoders are stand-ins (no torch, no chip); ClipHailoBackend.embed itself is tested in test_verify.py."""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import train_probe as tp  # noqa: E402

from sayguard.verify import LinearProbe  # noqa: E402

SPLIT_VALUE = {"train": 10, "val": 20, "test": 30}


def feat(crop: np.ndarray) -> np.ndarray:
    f = np.ones(512, np.float32)
    f[0] = float(np.asarray(crop).mean())
    return f


@pytest.fixture
def env(monkeypatch, tmp_path):
    e = types.SimpleNamespace(read=[], fits=[], chip=[], work=tmp_path / "work", root=tmp_path / "repo")
    (e.work / "models").mkdir(parents=True)
    e.hef = e.work / "models" / "clip.hef"
    e.hef.write_bytes(b"hef")
    monkeypatch.setattr(tp, "work_dir", lambda: e.work)
    monkeypatch.setattr(tp, "ROOT", e.root)
    monkeypatch.setattr(tp, "resolve", lambda p: e.work / str(p)[6:] if str(p).startswith("@work/") else Path(p))
    monkeypatch.setattr(tp, "load_config", lambda: {"verifier": {"hef": "@work/models/clip.hef"}})
    monkeypatch.setattr(tp, "require", lambda *a, **k: None)

    def crops(split, per, seed):
        e.read.append(split)
        return [np.full((32, 24, 3), SPLIT_VALUE[split] + i, np.uint8) for i in range(6)], np.arange(6) % 2

    def fit(tr, ytr, va, yva, device):
        e.fits.append((tr.shape, va.shape, device))
        W = np.zeros((2, 512), np.float32)
        W[1, 0] = 1.0
        return 0.75, 1e-3, W, np.zeros(2, np.float32)

    class FakePC:
        device = "cpu"

        def __init__(self, clip_path, probe_path):
            pass

        def load_encoder(self):
            pass

        def embed(self, images):
            return np.stack([feat(im) for im in images])

        def judge(self, crop_bgr):
            return True, ""

    class FakeHailo:
        def __init__(self, hef_path, probe_path):
            e.chip.append(("open", hef_path))

        def load_encoder(self):
            pass

        def embed(self, crops_bgr):
            crops_bgr = list(crops_bgr)
            e.chip.append(("embed", crops_bgr[0][0, 0].tolist()))
            return np.stack([feat(c) for c in crops_bgr])

        def close(self):
            e.chip.append(("close",))

    monkeypatch.setattr(tp, "crops", crops)
    monkeypatch.setattr(tp, "fit", fit)
    monkeypatch.setattr(tp, "ClipProbeBackend", FakePC)
    monkeypatch.setattr(tp, "ClipHailoBackend", FakeHailo)
    return e


def results(e, name):
    return json.loads((e.work / "results" / name).read_text(encoding="utf-8"))


def test_pc_default_never_reads_the_test_split_nor_writes_docs_results(env):
    tp.main([])
    assert env.read == ["train", "val"]
    res = results(env, "probe_train.json")
    assert res["val_accuracy"] == 0.75 and "test_accuracy" not in res
    assert res["latency_ms_one_crop"]["crops"] == "val (6)"
    assert (env.work / "models" / "helmet_probe.npz").is_file()
    assert not (env.root / "docs").exists()


def test_pc_final_test_scores_the_test_split_and_writes_docs_results(env):
    tp.main(["--final-test"])
    assert env.read == ["train", "val", "test"]
    docs = json.loads((env.root / "docs" / "results" / "probe_train.json").read_text(encoding="utf-8"))
    assert docs == results(env, "probe_train.json")
    assert docs["test_crops"] == {"helmet": 3, "head": 3} and "test_accuracy" in docs


@pytest.mark.parametrize("final", [False, True])
def test_hailo_keeps_head_and_results_under_work_only(env, final):
    tp.main(["--backend", "hailo"] + (["--final-test"] if final else []))
    assert env.read == ["train", "val"] + (["test"] if final else [])
    assert env.chip[0] == ("open", str(env.hef)) and env.chip[-1] == ("close",)
    assert env.fits == [((6, 512), (6, 512), "cpu")]
    probe = LinearProbe.load(env.work / "models" / "helmet_probe_hailo.npz")
    assert probe.W.shape == (2, 512)
    res = results(env, "probe_train_hailo.json")
    assert ("test_accuracy" in res) is final and "latency_ms_one_crop" not in res
    assert res["features"]["train"]["hef_sha256"] == tp.sha256(env.hef)
    assert not (env.root / "docs").exists()
    assert not (env.work / "results" / "probe_train.json").exists()


def test_hailo_features_only_then_fit_without_the_chip(env, monkeypatch):
    tp.main(["--backend", "hailo", "--features-only"])
    assert env.fits == [] and not (env.work / "models" / "helmet_probe_hailo.npz").exists()
    for split in ("train", "val"):
        with np.load(tp.feats_path(split)) as z:
            assert z["feats"].shape == (6, 512) and str(z["hef_sha256"]) == tp.sha256(env.hef)
    assert not tp.feats_path("test").exists()

    def no_chip(*a):
        raise AssertionError("the fit step must not open the chip")

    monkeypatch.setattr(tp, "ClipHailoBackend", no_chip)
    tp.main(["--backend", "hailo"])
    assert env.read == ["train", "val"] and len(env.fits) == 1
    assert (env.work / "models" / "helmet_probe_hailo.npz").is_file()


def test_crops_npz_replaces_the_dataset_for_train_and_val(env, tmp_path):
    rgb = np.zeros((4, 224, 224, 3), np.uint8)
    rgb[..., 0], rgb[..., 1], rgb[..., 2] = 1, 2, 3
    npz = tmp_path / "crops.npz"
    np.savez(npz, train_x=rgb, train_y=np.array([1, 0, 1, 0]), val_x=rgb[:2], val_y=np.array([1, 0]))
    tp.main(["--backend", "hailo", "--crops-npz", str(npz), "--out", str(tmp_path / "head.npz")])
    assert env.read == []
    assert ("embed", [3, 2, 1]) in env.chip                   # RGB in the file, BGR to the chip (as an alert crop)
    assert env.fits == [((4, 512), (2, 512), "cpu")]
    assert results(env, "probe_train_hailo.json")["features"]["val"]["crops"] == "crops.npz val_x"
    assert (tmp_path / "head.npz").is_file()


def test_crops_npz_with_test_crops_is_refused(env, tmp_path):
    """The held-out split must not reach the shared machine inside a crops file."""
    x = np.zeros((2, 224, 224, 3), np.uint8)
    npz = tmp_path / "all.npz"
    np.savez(npz, train_x=x, train_y=np.array([1, 0]), val_x=x, val_y=np.array([1, 0]), test_x=x, test_y=np.array([1, 0]))
    with pytest.raises(SystemExit):
        tp.main(["--backend", "hailo", "--crops-npz", str(npz)])
    assert not tp.feats_path("train").exists()


def test_no_crops_writes_no_features(env, monkeypatch):
    """No dataset here and no --crops-npz: stop, rather than cache 0 features that a later run would reuse."""
    monkeypatch.setattr(tp, "crops", lambda split, per, seed: ([], np.zeros(0, int)))
    with pytest.raises(SystemExit):
        tp.main(["--backend", "hailo", "--features-only"])
    assert not tp.feats_path("train").exists()


def test_results_name_the_head_they_scored(env):
    tp.main(["--backend", "hailo"])
    assert results(env, "probe_train_hailo.json")["head_sha256"] == tp.sha256(env.work / "models" / "helmet_probe_hailo.npz")


def test_features_from_two_hefs_are_refused(env):
    tp.main(["--backend", "hailo", "--features-only"])
    with np.load(tp.feats_path("val")) as z:
        np.savez(tp.feats_path("val"), feats=z["feats"], y=z["y"], crops=z["crops"], hef_sha256="other")
    with pytest.raises(SystemExit):
        tp.main(["--backend", "hailo"])


@pytest.mark.parametrize("flag", [["--features-only"], ["--refresh"], ["--hef", "x.hef"]])
def test_hailo_only_flags_are_refused_for_pc(flag):
    with pytest.raises(SystemExit):
        tp.parse_args(flag)
