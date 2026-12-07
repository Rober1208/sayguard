"""Unit tests for hailo/build_clip.py (Issue #18, Task A4).

Pure-Python unit tests covering:
  - Dataset path resolution and fallbacks
  - Strict calibration sampling (train split only, 32 per class, float32, [0, 255] range)
  - Preprocessing boundary contract (host geometry vs chip normalization)
  - Model script generation (.alls) with dynamic optimization levels and calibset sizes without duplicate directives
  - Input validation and exception paths (missing files, invalid shapes, odd calibration sizes)
  - Runner validation and CLI stage orchestration (parse, optimize, compile, all)
  - Mocked ClientRunner flows, custom input tensor names, and file installation
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from hailo import build_clip


def test_resolve_calib_npz_custom_path_exists(tmp_path: Path):
    dummy_npz = tmp_path / "custom.npz"
    dummy_npz.write_text("dummy", encoding="utf-8")
    assert build_clip.resolve_calib_npz(dummy_npz) == dummy_npz
    assert build_clip.resolve_calib_npz(str(dummy_npz)) == dummy_npz


def test_resolve_calib_npz_custom_path_missing(tmp_path: Path):
    missing_npz = tmp_path / "nonexistent.npz"
    with pytest.raises(FileNotFoundError, match="Specified calibration npz does not exist"):
        build_clip.resolve_calib_npz(missing_npz)


def test_resolve_calib_npz_default():
    resolved = build_clip.resolve_calib_npz()
    assert isinstance(resolved, Path)
    assert resolved.name in ("yesno_crops_trainval.npz", "yesno_crops.npz")


def test_calib_set_strictly_training_split(tmp_path: Path):
    """Test that calib_set draws strictly from train split and balances classes."""
    npz_path = tmp_path / "test_crops.npz"
    # Create synthetic splits: 100 train, 20 val, 20 test
    train_x = np.full((100, 224, 224, 3), 10, dtype=np.uint8)
    train_y = np.array([0] * 50 + [1] * 50)
    val_x = np.full((20, 224, 224, 3), 50, dtype=np.uint8)
    val_y = np.array([0] * 10 + [1] * 10)
    test_x = np.full((20, 224, 224, 3), 99, dtype=np.uint8)
    test_y = np.array([0] * 10 + [1] * 10)

    np.savez(npz_path, train_x=train_x, train_y=train_y, val_x=val_x, val_y=val_y, test_x=test_x, test_y=test_y)

    calib = build_clip.calib_set(npz_path, n=64)

    assert isinstance(calib, np.ndarray)
    assert calib.shape == (64, 224, 224, 3)
    assert calib.dtype == np.float32
    # All sampled values must be 10 (from train_x), NEVER 50 (val) or 99 (test)
    assert np.all(calib == 10.0)


def test_calib_set_odd_or_nonpositive_size(tmp_path: Path):
    dummy_npz = tmp_path / "dummy.npz"
    dummy_npz.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="calibset size n must be a positive even integer"):
        build_clip.calib_set(dummy_npz, n=65)
    with pytest.raises(ValueError, match="calibset size n must be a positive even integer"):
        build_clip.calib_set(dummy_npz, n=0)


def test_calib_set_missing_file(tmp_path: Path):
    missing_path = tmp_path / "none.npz"
    with pytest.raises(FileNotFoundError, match="Calibration npz not found"):
        build_clip.calib_set(missing_path, n=64)


def test_calib_set_missing_keys(tmp_path: Path):
    bad_npz = tmp_path / "bad.npz"
    np.savez(bad_npz, dummy=np.zeros(10))
    with pytest.raises(KeyError, match="Expected 'train_x' and 'train_y'"):
        build_clip.calib_set(bad_npz, n=64)


def test_calib_set_insufficient_samples(tmp_path: Path):
    small_npz = tmp_path / "small.npz"
    train_x = np.zeros((10, 224, 224, 3), dtype=np.uint8)
    train_y = np.array([0] * 5 + [1] * 5)
    np.savez(small_npz, train_x=train_x, train_y=train_y)
    with pytest.raises(ValueError, match="Insufficient training crops"):
        build_clip.calib_set(small_npz, n=64)


def test_calib_set_unexpected_shape(tmp_path: Path):
    bad_shape_npz = tmp_path / "bad_shape.npz"
    train_x = np.zeros((100, 112, 112, 3), dtype=np.uint8)
    train_y = np.array([0] * 50 + [1] * 50)
    np.savez(bad_shape_npz, train_x=train_x, train_y=train_y)
    with pytest.raises(ValueError, match="Unexpected calibration shape"):
        build_clip.calib_set(bad_shape_npz, n=64)


def test_calib_set_prenormalized_warning(tmp_path: Path, capsys):
    npz_path = tmp_path / "normalized.npz"
    train_x = np.zeros((100, 224, 224, 3), dtype=np.uint8)  # max is 0 <= 1.0
    train_y = np.array([0] * 50 + [1] * 50)
    np.savez(npz_path, train_x=train_x, train_y=train_y)
    build_clip.calib_set(npz_path, n=64)
    captured = capsys.readouterr()
    assert "Warning: calibration images have max <= 1.0" in captured.err


@pytest.fixture
def no_zoo(tmp_path: Path, monkeypatch):
    """Use the built-in copy of the Model Zoo v5.4.0 model script."""
    monkeypatch.setattr(build_clip, "ZOO_ALLS", tmp_path / "no_zoo" / "clip.alls")


def test_get_model_script_default(no_zoo):
    script = build_clip.get_model_script(calib_size=64)
    # Check normalization parameters matching Model Zoo clip_vit_b_32_image_encoder.alls
    assert "norm1 = normalization(" in script
    assert "122.77" in script
    assert "116.7" in script
    assert "104.0" in script
    # default keeps the Model Zoo flavor line: level 0, no weight compression
    assert "model_optimization_flavor(optimization_level=0, compression_level=0)" in script
    assert "calibset_size=64" in script
    # Exactly one occurrence of each directive
    assert script.count("model_optimization_flavor(") == 1
    assert script.count("model_optimization_config(calibration") == 1


# hailo_model_zoo/cfg/alls/generic/clip_vit_b_32_image_encoder.alls at tag v5.4.0 (commit 49039700),
# copied from `git show v5.4.0:<path>`; the build on Colab used this file.
ZOO_V540_ALLS = """\
norm1 = normalization([122.7709383, 116.7460125, 104.09373615000001], [68.5005327, 66.6321579, 70.32316304999999])
model_optimization_flavor(optimization_level=0, compression_level=0)
quantization_param({ew_add*}, precision_mode=a16_w16)
quantization_param({norm*}, precision_mode=a16_w16)
quantization_param([slice1], precision_mode=a16_w16)
quantization_param([conv1, format_conversion1], precision_mode=a16_w16)
pre_quantization_optimization(layer_norm_decomposition, equalization=disabled, bit_decomposition_mode=uniform_precision)
model_optimization_config(calibration, calibset_size=64)
"""


def test_builtin_script_is_the_model_zoo_v540_alls():
    assert build_clip.DEFAULT_MODEL_SCRIPT.splitlines() == ZOO_V540_ALLS.strip().splitlines()


def test_get_model_script_default_equals_zoo_alls(tmp_path: Path, monkeypatch):
    """With a Model Zoo checkout, the default script is the zoo's alls line for line."""
    zoo_alls = tmp_path / "clip_vit_b_32_image_encoder.alls"
    zoo_alls.write_text(ZOO_V540_ALLS, encoding="utf-8")
    monkeypatch.setattr(build_clip, "ZOO_ALLS", zoo_alls)
    script = build_clip.get_model_script()
    assert sorted(script.strip().splitlines()) == sorted(ZOO_V540_ALLS.strip().splitlines())


def test_get_model_script_level_keeps_compression_off(no_zoo):
    script = build_clip.get_model_script(level=1)
    assert "model_optimization_flavor(optimization_level=1, compression_level=0)" in script
    assert "optimization_level=0" not in script
    assert script.count("model_optimization_flavor(") == 1


def test_get_model_script_overrides_no_duplicates(no_zoo):
    extra_line = "allocator_param(bandwidth_limit=1000)"
    script = build_clip.get_model_script(level=2, calib_size=128, extra=[extra_line])
    assert "model_optimization_flavor(optimization_level=2, compression_level=0)" in script
    assert "optimization_level=0" not in script
    assert "calibset_size=128" in script
    assert "calibset_size=64" not in script
    assert extra_line in script
    assert script.count("model_optimization_flavor(") == 1
    assert script.count("model_optimization_config(calibration") == 1


def test_require_runner_failure(monkeypatch):
    monkeypatch.setattr(build_clip, "ClientRunner", None)
    with pytest.raises(SystemExit, match="hailo_sdk_client is not installed"):
        build_clip.require_runner()


def test_require_runner_success(monkeypatch):
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())
    build_clip.require_runner()


def test_parse_missing_files(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())
    with pytest.raises(FileNotFoundError, match="Specified HAR not found"):
        build_clip.parse(har_path=str(tmp_path / "not_there.har"))
    with pytest.raises(FileNotFoundError, match="Specified ONNX not found"):
        build_clip.parse(onnx_path=str(tmp_path / "not_there.onnx"))


def test_parse_same_file_har(tmp_path: Path, monkeypatch):
    """Verify shutil.SameFileError is avoided when har_path is already out_har."""
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())

    out_har = tmp_path / "clip_vit_b_32.har"
    out_har.write_text("existing_content", encoding="utf-8")

    # Should not raise SameFileError
    res = build_clip.parse(har_path=str(out_har))
    assert res == out_har


def test_parse_onnx_custom_input_name(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    mock_runner = MagicMock()
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock(return_value=mock_runner))

    onnx_file = tmp_path / "clip.onnx"
    onnx_file.write_text("onnx_bytes", encoding="utf-8")

    out = build_clip.parse(onnx_path=str(onnx_file), input_name="images")
    assert out == tmp_path / "clip_vit_b_32.har"
    mock_runner.translate_onnx_model.assert_called_once_with(
        str(onnx_file), "clip_vit_b_32", net_input_shapes={"images": [1, 3, 224, 224]}
    )
    mock_runner.save_har.assert_called_once_with(str(out))


def test_parse_hailomz_runs_in_build_dir(tmp_path: Path, monkeypatch):
    """hailomz parse has no output-path flag: it must run in BUILD, and its <zoo name>.har is copied."""
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())
    calls = []

    def fake_run(cmd, cwd=None, **kw):
        calls.append((cmd, cwd))
        (Path(cwd) / "clip_vit_b_32_image_encoder.har").write_bytes(b"HAR")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(build_clip.subprocess, "run", fake_run)
    out = build_clip.parse()
    assert calls == [(["hailomz", "parse", "clip_vit_b_32_image_encoder", "--hw-arch", "hailo10h"], str(tmp_path))]
    assert out == tmp_path / "clip_vit_b_32.har"
    assert out.read_bytes() == b"HAR"


def test_parse_hailomz_failure_reports_stderr(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())
    monkeypatch.setattr(build_clip.subprocess, "run",
                        MagicMock(return_value=MagicMock(returncode=2, stdout="", stderr="unrecognized arguments")))
    with pytest.raises(RuntimeError, match="unrecognized arguments"):
        build_clip.parse()


def test_parse_hailomz_missing(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())
    monkeypatch.setattr(build_clip.subprocess, "run", MagicMock(side_effect=FileNotFoundError("hailomz")))
    with pytest.raises(RuntimeError, match="hailomz is not on PATH"):
        build_clip.parse()


def test_calib_indices_balanced_and_in_train():
    y = np.array([0] * 70 + [1] * 40)
    pick = build_clip.calib_indices(y, 64)
    assert len(pick) == 64 and len(set(pick.tolist())) == 64
    assert (y[pick] == 0).sum() == 32 and (y[pick] == 1).sum() == 32
    assert pick[0] == 0 and pick[31] == 69 and pick[32] == 70 and pick[63] == 109


def test_cosine_to_reference():
    ref = np.array([[1.0, 0.0], [0.0, 2.0]], dtype=np.float32)
    feats = np.array([[3.0, 0.0], [1.0, 1.0]], dtype=np.float32)
    c = build_clip.cosine_to_reference(feats.reshape(2, 1, 1, 2), ref)   # emulator output is 1x1x512 per crop
    assert np.allclose(c, [1.0, np.sqrt(0.5)])
    with pytest.raises(ValueError, match="shapes differ"):
        build_clip.cosine_to_reference(feats, np.ones((3, 2), dtype=np.float32))


def test_optimize_and_compile_write_build_record(tmp_path: Path, monkeypatch, no_zoo):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    mock_runner = MagicMock()
    mock_runner.compile.return_value = b"HEF_BYTES"
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock(return_value=mock_runner))
    base_har = tmp_path / "clip_vit_b_32.har"
    base_har.write_bytes(b"base")
    npz_file = tmp_path / "calib.npz"
    np.savez(npz_file, train_x=np.full((80, 224, 224, 3), 200, dtype=np.uint8), train_y=np.array([0] * 40 + [1] * 40))

    opt = build_clip.optimize(har_path=str(base_har), npz_path=str(npz_file))
    opt.write_bytes(b"optimized")   # the mock runner does not write the HAR
    rec = json.loads((tmp_path / "clip_vit_b_32_optimize.json").read_text(encoding="utf-8"))
    assert rec["calibration"]["split"] == "train" and rec["calibration"]["size"] == 64
    assert rec["calibration"]["per_class"] == {"0": 32, "1": 32}
    assert rec["calibration"]["npz_sha256"] == build_clip.sha256_file(npz_file)
    assert "optimization_level=0, compression_level=0" in rec["model_script"]

    build_clip.compile_hef(har_path=str(opt))
    b = json.loads((tmp_path / "clip_vit_b_32_build.json").read_text(encoding="utf-8"))
    assert b["hef_sha256"] == hashlib.sha256(b"HEF_BYTES").hexdigest()
    assert b["hef_bytes"] == len(b"HEF_BYTES")
    assert b["calibration"]["train_indices"] == rec["calibration"]["train_indices"]
    assert b["optimized_har_sha256"] == build_clip.sha256_file(opt)


def test_optimize_missing_base_har(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())
    with pytest.raises(FileNotFoundError, match="Base HAR not found"):
        build_clip.optimize(har_path=str(tmp_path / "missing.har"))


def test_optimize(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    mock_runner = MagicMock()
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock(return_value=mock_runner))

    base_har = tmp_path / "clip_vit_b_32.har"
    base_har.write_text("base_har", encoding="utf-8")

    npz_file = tmp_path / "calib.npz"
    train_x = np.zeros((100, 224, 224, 3), dtype=np.uint8)
    train_y = np.array([0] * 50 + [1] * 50)
    np.savez(npz_file, train_x=train_x, train_y=train_y)

    out = build_clip.optimize(har_path=str(base_har), npz_path=str(npz_file), level=1, calib_size=64)
    assert out == tmp_path / "clip_vit_b_32_optimized.har"
    mock_runner.load_model_script.assert_called_once()
    mock_runner.optimize.assert_called_once()
    mock_runner.save_har.assert_called_once_with(str(out))


def test_compile_hef_missing_optimized_har(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())
    with pytest.raises(FileNotFoundError, match="Optimized HAR not found"):
        build_clip.compile_hef(har_path=str(tmp_path / "missing_opt.har"))


def test_compile_hef_install_path_alone(tmp_path: Path, monkeypatch):
    """Verify install_path works even if install flag is omitted."""
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    monkeypatch.setattr(build_clip, "WORK", tmp_path / "work")
    mock_runner = MagicMock()
    mock_runner.compile.return_value = b"HEF_TEST_BYTES"
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock(return_value=mock_runner))

    opt_har = tmp_path / "clip_vit_b_32_optimized.har"
    opt_har.write_text("opt_har", encoding="utf-8")

    install_target = tmp_path / "custom_install" / "clip.hef"
    out_hef = build_clip.compile_hef(har_path=str(opt_har), install_path=str(install_target))
    assert out_hef.exists()
    assert install_target.exists()
    assert install_target.read_bytes() == b"HEF_TEST_BYTES"


def test_main_cli_stages(tmp_path: Path, monkeypatch):
    mock_parse = MagicMock(return_value=Path("mock.har"))
    mock_optimize = MagicMock(return_value=Path("mock_opt.har"))
    mock_compile = MagicMock()
    mock_cosine = MagicMock()

    monkeypatch.setattr(build_clip, "BUILD", tmp_path / "build")   # main() creates BUILD
    monkeypatch.setattr(build_clip, "parse", mock_parse)
    monkeypatch.setattr(build_clip, "optimize", mock_optimize)
    monkeypatch.setattr(build_clip, "compile_hef", mock_compile)
    monkeypatch.setattr(build_clip, "cosine", mock_cosine)

    # Test cosine CLI
    monkeypatch.setattr(sys, "argv", ["build_clip.py", "cosine", "--npz", "c.npz", "--out", "o.json"])
    build_clip.main()
    mock_cosine.assert_called_with(None, "c.npz", tag="", split="val", batch=32, out="o.json")

    # Test parse CLI
    monkeypatch.setattr(sys, "argv", ["build_clip.py", "parse", "--onnx", "test.onnx", "--input-name", "images"])
    build_clip.main()
    mock_parse.assert_called_with("test.onnx", None, input_name="images")

    # Test optimize CLI
    monkeypatch.setattr(sys, "argv", ["build_clip.py", "optimize", "--level", "2", "--calib-size", "128"])
    build_clip.main()
    mock_optimize.assert_called_with(None, None, level=2, calib_size=128, extra=[], tag="")

    # Test compile CLI
    monkeypatch.setattr(sys, "argv", ["build_clip.py", "compile", "--performance", "--install"])
    build_clip.main()
    mock_compile.assert_called_with(None, tag="", performance=True, install=True, install_path=None)

    # Test all CLI
    monkeypatch.setattr(sys, "argv", ["build_clip.py", "all", "--install"])
    build_clip.main()
    mock_parse.assert_called_with(None, None, input_name="input")
    mock_optimize.assert_called_with("mock.har", None, level=None, calib_size=64, extra=[], tag="")
    mock_compile.assert_called_with("mock_opt.har", tag="", performance=False, install=True, install_path=None)


# ---- cosine stage, with stand-ins for the DFC emulator and TensorFlow -------------------------------

class _FakeDataset:
    def __init__(self, gen):
        self.gen = gen


def _fake_dfc_modules(monkeypatch):
    """hailo_sdk_client.InferenceContext and the bits of tensorflow that cosine() touches."""
    import types
    ctx = types.SimpleNamespace(SDK_FP_OPTIMIZED="fp", SDK_QUANTIZED="q")
    monkeypatch.setitem(sys.modules, "hailo_sdk_client", types.SimpleNamespace(InferenceContext=ctx))
    tf = types.SimpleNamespace(
        float32="f32", int32="i32", TensorSpec=lambda *a, **k: None,
        data=types.SimpleNamespace(Dataset=types.SimpleNamespace(
            from_generator=lambda gen, output_signature=None: _FakeDataset(gen))))
    monkeypatch.setitem(sys.modules, "tensorflow", tf)


class _FakeEmulatorRunner:
    """fp context returns the val PyTorch features themselves; the quantized one breaks crop 2."""

    def __init__(self, feats):
        self.feats = feats
        self.contexts = []

    def infer_context(self, ctx_type):
        self.contexts.append(ctx_type)
        from contextlib import nullcontext
        return nullcontext(ctx_type)

    def infer(self, ctx, dataset, batch_size):
        ids = [int(meta["id"]) for _, meta in dataset.gen()]
        f = self.feats[ids].copy()
        if ctx == "q":
            f[2] = -f[2] + 0.01   # one crop goes wrong on the INT8 path
        return f.reshape(len(ids), 1, 1, -1)


def _cosine_npz(tmp_path: Path) -> tuple[Path, np.ndarray]:
    rng = np.random.default_rng(0)
    val_torch = rng.normal(size=(6, 8)).astype(np.float32)
    npz = tmp_path / "trainval.npz"
    np.savez(npz, train_x=np.zeros((4, 224, 224, 3), np.uint8), train_y=np.array([0, 0, 1, 1]),
             train_torch=rng.normal(size=(4, 8)).astype(np.float32),
             val_x=np.zeros((6, 224, 224, 3), np.uint8), val_y=np.zeros(6, int), val_torch=val_torch)
    return npz, val_torch


def test_cosine_stage_scores_val_against_its_own_torch_features(tmp_path: Path, monkeypatch):
    _fake_dfc_modules(monkeypatch)
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    npz, val_torch = _cosine_npz(tmp_path)
    runner = _FakeEmulatorRunner(val_torch)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock(return_value=runner))
    har = tmp_path / "clip_vit_b_32_optimized.har"
    har.write_bytes(b"opt")
    # a build record compiled from this HAR (the --performance name) and a stale one from another HAR
    (tmp_path / "clip_vit_b_32_perf_build.json").write_text(json.dumps(
        {"optimized_har_sha256": build_clip.sha256_file(har), "hef": "clip_vit_b_32_perf.hef",
         "hef_sha256": "aaa", "env": {"dfc_version": "5.4.0"}}), encoding="utf-8")
    (tmp_path / "clip_vit_b_32_build.json").write_text(json.dumps(
        {"optimized_har_sha256": "other", "hef": "clip_vit_b_32.hef", "hef_sha256": "stale"}), encoding="utf-8")

    (tmp_path / "clip_vit_b_32_optimize.json").write_text(json.dumps(
        {"calibration": {"npz": "trainval.npz", "split": "train", "size": 64, "per_class": {"0": 32, "1": 32}},
         "model_script_sha256": "abcdef0123456789"}), encoding="utf-8")

    out_dir = tmp_path / "repo_results"
    out = build_clip.cosine(har_path=str(har), npz_path=str(npz), out=str(out_dir / "res.json"))
    res = json.loads(out.read_text(encoding="utf-8"))
    assert sorted(p.name for p in out_dir.iterdir()) == ["res.json"]   # no binary next to --out
    assert res["calibration"]["size"] == 64 and res["calibration"]["split"] == "train"
    assert "64 train crops" in res["note"] and "abcdef012345" in res["note"]
    assert runner.contexts == ["fp", "q"]
    assert res["crops"] == {"val": 6}
    assert res["cosine_to_pytorch"]["fp_optimized"] == 1.0
    assert res["cosine_to_pytorch"]["quantized"] < 1.0
    assert res["below_0_9"] == {"fp_optimized": 0, "quantized": 1}
    assert list(res["lowest_crops"]["quantized"])[0] == "val[2]"
    assert res["hef_sha256"] == {"clip_vit_b_32_perf.hef": "aaa"}   # the stale record is not used
    assert res["dfc_version"] == "5.4.0"
    per_crop = np.load(tmp_path / "res.per_crop.npz")
    assert res["per_crop_file"] == "res.per_crop.npz"
    assert per_crop["quantized"].argmin() == 2 and per_crop["quantized"].shape == (6,)


def test_cosine_stage_without_matching_build_record(tmp_path: Path, monkeypatch, capsys):
    _fake_dfc_modules(monkeypatch)
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    npz, val_torch = _cosine_npz(tmp_path)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock(return_value=_FakeEmulatorRunner(val_torch)))
    har = tmp_path / "clip_vit_b_32_optimized.har"
    har.write_bytes(b"opt")
    out = build_clip.cosine(har_path=str(har), npz_path=str(npz))
    assert out == tmp_path / "clip_hef_int8.json"
    assert "hef_sha256" not in json.loads(out.read_text(encoding="utf-8"))
    assert "hef_sha256 is not recorded" in capsys.readouterr().err


def test_cosine_stage_refuses_the_test_split(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())
    with pytest.raises(ValueError, match="held out"):
        build_clip.cosine(npz_path=str(tmp_path / "x.npz"), split="test")


def test_cosine_stage_missing_split_keys(tmp_path: Path, monkeypatch):
    _fake_dfc_modules(monkeypatch)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())
    har = tmp_path / "opt.har"
    har.write_bytes(b"opt")
    npz = tmp_path / "train_only.npz"
    np.savez(npz, train_x=np.zeros((2, 224, 224, 3), np.uint8), train_y=np.array([0, 1]))
    with pytest.raises(KeyError, match="val_torch"):
        build_clip.cosine(har_path=str(har), npz_path=str(npz))


def test_cosine_stage_default_har_follows_the_tag(tmp_path: Path, monkeypatch):
    _fake_dfc_modules(monkeypatch)
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    npz, val_torch = _cosine_npz(tmp_path)
    make_runner = MagicMock(return_value=_FakeEmulatorRunner(val_torch))
    monkeypatch.setattr(build_clip, "ClientRunner", make_runner)
    (tmp_path / "clip_vit_b_32_optimized.har").write_bytes(b"plain")
    (tmp_path / "clip_vit_b_32_perf_optimized.har").write_bytes(b"perf")
    build_clip.cosine(npz_path=str(npz), tag="_perf")
    assert make_runner.call_args.kwargs["har"] == str(tmp_path / "clip_vit_b_32_perf_optimized.har")


def test_build_env_warns_on_another_model_zoo_tag(monkeypatch, capsys):
    monkeypatch.setattr(build_clip.subprocess, "run",
                        MagicMock(return_value=MagicMock(returncode=0, stdout="v5.5.0\n")))
    info = build_clip.build_env()
    assert info["model_zoo_tag"] == "v5.5.0"
    assert "not v5.4.0" in capsys.readouterr().err


def test_cosine_note_without_optimize_record(tmp_path: Path, monkeypatch):
    _fake_dfc_modules(monkeypatch)
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    npz, val_torch = _cosine_npz(tmp_path)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock(return_value=_FakeEmulatorRunner(val_torch)))
    har = tmp_path / "custom.har"
    har.write_bytes(b"opt")
    res = json.loads(build_clip.cosine(har_path=str(har), npz_path=str(npz)).read_text(encoding="utf-8"))
    assert "not recorded" in res["note"] and "calibration" not in res


# ---- what reaches the DFC ---------------------------------------------------------------------------

def test_optimize_feeds_the_64_train_crops(tmp_path: Path, monkeypatch, no_zoo):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    mock_runner = MagicMock()
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock(return_value=mock_runner))
    base_har = tmp_path / "clip_vit_b_32.har"
    base_har.write_bytes(b"base")
    # every train crop has its own pixel value (its index) so the calibration batch can be traced back
    y = np.array([0] * 50 + [1] * 50)
    train_x = np.broadcast_to(np.arange(100, dtype=np.uint8)[:, None, None, None], (100, 224, 224, 3)).copy()
    npz = tmp_path / "c.npz"
    np.savez(npz, train_x=train_x, train_y=y, val_x=np.full((4, 224, 224, 3), 255, np.uint8))
    build_clip.optimize(har_path=str(base_har), npz_path=str(npz))
    (calib,), _ = mock_runner.optimize.call_args
    assert calib.shape == (64, 224, 224, 3) and calib.dtype == np.float32
    assert calib[:, 0, 0, 0].astype(int).tolist() == build_clip.calib_indices(y, 64).tolist()
    assert calib.max() < 100   # nothing from val (255)


def test_compile_performance_writes_its_own_files(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    mock_runner = MagicMock()
    mock_runner.compile.return_value = b"PERF"
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock(return_value=mock_runner))
    opt = tmp_path / "clip_vit_b_32_optimized.har"
    opt.write_bytes(b"opt")
    out = build_clip.compile_hef(har_path=str(opt), performance=True)
    mock_runner.load_model_script.assert_called_once_with(
        "performance_param(compiler_optimization_level=max)", append=True)
    assert out == tmp_path / "clip_vit_b_32_perf.hef"
    assert (tmp_path / "clip_vit_b_32_perf_build.json").is_file()
    assert not (tmp_path / "clip_vit_b_32.hef").exists() and not (tmp_path / "clip_vit_b_32_build.json").exists()


def test_compile_install_default_destination(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path / "build")
    monkeypatch.setattr(build_clip, "WORK", tmp_path / "work")
    (tmp_path / "build").mkdir()
    mock_runner = MagicMock()
    mock_runner.compile.return_value = b"HEF"
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock(return_value=mock_runner))
    opt = tmp_path / "build" / "clip_vit_b_32_optimized.har"
    opt.write_bytes(b"opt")
    build_clip.compile_hef(har_path=str(opt), install=True)
    assert (tmp_path / "work" / "models" / "clip_vit_b_32.hef").read_bytes() == b"HEF"


def test_parse_hailomz_ok_but_no_har_and_stale_har_ignored(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(build_clip, "BUILD", tmp_path)
    monkeypatch.setattr(build_clip, "ClientRunner", MagicMock())
    (tmp_path / "clip_vit_b_32_image_encoder.har").write_bytes(b"OLD RUN")   # left from an earlier run
    monkeypatch.setattr(build_clip.subprocess, "run",
                        MagicMock(return_value=MagicMock(returncode=0, stdout="", stderr="")))
    with pytest.raises(RuntimeError, match="missing"):
        build_clip.parse()
    assert not (tmp_path / "clip_vit_b_32.har").exists()
