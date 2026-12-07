"""Train the hard-hat yes/no head the alert verifier uses.

Frozen CLIP ViT-B/32 image encoder -> unit-norm 512-d feature -> 2x512 linear head.  The crops are the
head-and-shoulders crops an alert produces (eval_vlm.alert_crop); the head is fitted on the train split and
its weight decay picked on val.  Features come from the serving code, so training and the live check match:

  --backend pc     sayguard.verify.ClipProbeBackend, PyTorch        -> verifier.probe (@work/models/helmet_probe.npz)
  --backend hailo  sayguard.verify.ClipHailoBackend, the CLIP HEF   -> @work/models/helmet_probe_hailo.npz
                   on the UGen300

The held-out test split is read only with --final-test: that flag is for the one scored run the team lead
schedules (AGENTS.md section 6), never for picking anything.  Results go to @work/results/; only a --final-test
run of the PC backend also writes docs/results/ (numbers measured on the chip stay out of the repo, AGENTS.md
section 8).

With --backend hailo the chip run and the fit may be two processes (the Python with HailoRT need not have
PyTorch): the chip writes each split's features to @work/results/probe_hailo_feats_<split>.npz, --features-only
stops there, and a run without it fits on those files (--refresh computes them again).

    python scripts/train_probe.py                                         # PC
    python scripts/train_probe.py --backend hailo --features-only        # on the chip (HailoRT)
    python scripts/train_probe.py --backend hailo                        # fit on the CPU (PyTorch)

--crops-npz FILE takes the train and val crops from a file (train_x, train_y, val_x, val_y; RGB uint8, labels
1 = hard hat; a file that also holds test crops is refused), such as yesno_crops_trainval.npz, instead of
@work/datasets/helmet/images/.  For --final-test on another PC, copying this PC's probe_hailo_feats_train/val.npz
into its @work/results first makes it fit exactly these features: only test then runs through the chip.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np

if __name__ == "__main__":
    # PyTorch before sayguard: importing sayguard adds HailoRT's bin folder to the DLL search path (C5), and the
    # MSVC runtime DLLs shipped there make a later `import torch` fail (WinError 1114 on c10.dll).  Not on import
    # from the tests, which must not load torch; the HailoRT-only Python has no torch, and needs none.
    try:
        import torch  # noqa: F401
    except ImportError:
        pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from eval_yesno import crops  # noqa: E402
from sayguard.config import load_config, resolve, work_dir  # noqa: E402
from sayguard.resources import require  # noqa: E402
from sayguard.verify import ClipHailoBackend, ClipProbeBackend, LinearProbe  # noqa: E402

SCALE = 10.0
SPLITS = {"train": (1500, 1), "val": (300, 2), "test": (100, 0)}     # crops per class, seed: as eval_yesno
HAILO_OUT = "@work/models/helmet_probe_hailo.npz"


def fit(tr: np.ndarray, ytr: np.ndarray, va: np.ndarray, yva: np.ndarray, device: str):
    """The eval_yesno.py recipe: AdamW, 300 full-batch steps, weight decay chosen on val."""
    import torch
    torch.manual_seed(0)
    X, Y, V = (torch.tensor(a, device=device) for a in (tr * SCALE, ytr, va * SCALE))
    best = None
    for wd in (0.0, 1e-4, 1e-3, 1e-2):
        head = torch.nn.Linear(X.shape[1], 2).to(device)
        opt = torch.optim.AdamW(head.parameters(), lr=1e-2, weight_decay=wd)
        for _ in range(300):
            opt.zero_grad()
            torch.nn.functional.cross_entropy(head(X), Y).backward()
            opt.step()
        with torch.inference_mode():
            acc = float((head(V).argmax(1).cpu().numpy() == yva).mean())
        if best is None or acc > best[0]:
            best = (acc, wd, head.weight.detach().cpu().numpy(), head.bias.detach().cpu().numpy())
    return best


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Train the 2x512 yes/no head of the alert verifier.")
    ap.add_argument("--backend", choices=("pc", "hailo"), default="pc",
                    help="pc: CLIP in PyTorch; hailo: the CLIP HEF on the UGen300 (verifier.backend clip_hailo)")
    ap.add_argument("--final-test", action="store_true",
                    help="also score the held-out test split: only for the one run the team lead schedules")
    ap.add_argument("--crops-npz", help="train/val crops from this file instead of the dataset folder")
    ap.add_argument("--hef", help="CLIP HEF for --backend hailo (default: verifier.hef)")
    ap.add_argument("--out", help=f"head file (default: verifier.probe for pc, {HAILO_OUT} for hailo)")
    ap.add_argument("--features-only", action="store_true", help="hailo: compute the features on the chip, no fit")
    ap.add_argument("--results-name", help="results file in @work/results (default probe_train.json, "
                                           "probe_train_hailo.json with --backend hailo): another head, such as the "
                                           "gate's vest probe, must not overwrite the hard-hat one's record")
    ap.add_argument("--refresh", action="store_true", help="hailo: compute the features again even if saved")
    a = ap.parse_args(argv)
    if a.backend == "pc" and (a.features_only or a.refresh or a.hef):
        ap.error("--features-only, --refresh and --hef are for --backend hailo")
    return a


def unit(f: np.ndarray) -> np.ndarray:
    return f / np.linalg.norm(f, axis=1, keepdims=True)


def load_crops(split: str, crops_npz: str | None) -> tuple[list, np.ndarray, str]:
    """[(RGB uint8 crop)], labels (1 = hard hat), where they came from.  Test always comes from the dataset."""
    if crops_npz and split != "test":
        with np.load(crops_npz) as z:
            if any(k.startswith("test") for k in z.files):
                # the held-out test split must not travel with the train/val crops (AGENTS.md section 8, rule 9)
                raise SystemExit(f"{Path(crops_npz).name} holds test crops: use a file with the train and val splits only")
            return list(z[f"{split}_x"]), np.asarray(z[f"{split}_y"]), f"{Path(crops_npz).name} {split}_x"
    per, seed = SPLITS[split]
    x, y = crops(split, per, seed=seed)
    return x, y, f"datasets/helmet/images/{split} ({per} per class, seed {seed})"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def feats_path(split: str) -> Path:
    return work_dir() / "results" / f"probe_hailo_feats_{split}.npz"


def hailo_features(splits: list[str], args, vcfg: dict) -> tuple[dict, dict]:
    """{split: (unit features, labels)}, {split: where the crops came from, which HEF}.  A split's features are
    computed on the chip only when its file is missing (or with --refresh)."""
    hef = Path(args.hef) if args.hef else Path(resolve(vcfg.get("hef", "@work/models/clip_vit_b_32.hef")))
    enc = None
    data, meta = {}, {}
    try:
        for split in splits:
            path = feats_path(split)
            if args.refresh or not path.is_file():
                if enc is None:
                    require("train_probe", ram_gb=2.0)
                    enc = ClipHailoBackend(str(hef), "")
                    enc.load_encoder()
                    hef_sha = sha256(hef)
                x, y, source = load_crops(split, args.crops_npz)
                if not len(y):
                    raise SystemExit(f"no {split} crops ({source}): no dataset here? pass --crops-npz")
                f = enc.embed(np.ascontiguousarray(im[:, :, ::-1]) for im in x)     # RGB -> BGR, as an alert crop
                path.parent.mkdir(parents=True, exist_ok=True)
                np.savez(path, feats=f, y=y, crops=source, hef_sha256=hef_sha)
                print(split, len(y), "crops through the CLIP HEF ->", path.name)
            with np.load(path) as z:
                data[split] = (unit(z["feats"]), np.asarray(z["y"]))
                meta[split] = {"crops": str(z["crops"]), "hef_sha256": str(z["hef_sha256"])}
    finally:
        if enc is not None:
            enc.close()
    if len({m["hef_sha256"] for m in meta.values()}) > 1:
        raise SystemExit(f"the splits' features come from different HEFs ({meta}): run again with --refresh")
    return data, meta


def main(argv=None) -> None:
    args = parse_args(argv)
    vcfg = load_config().get("verifier", {})
    splits = ["train", "val"] + (["test"] if args.final_test else [])

    if args.backend == "hailo":
        data, meta = hailo_features(splits, args, vcfg)
        if args.features_only:
            print("features saved; fit on the CPU with: python scripts/train_probe.py --backend hailo"
                  + (" --final-test" if args.final_test else ""))
            return
        out_path = Path(resolve(args.out or HAILO_OUT))
        enc, device = None, "cpu"
        res = {"encoder": "CLIP ViT-B/32 HEF on the UGen300 (verifier.backend clip_hailo), frozen", "features": meta}
    else:
        require("train_probe", gpu_gb=1.0, ram_gb=2.0)
        clip_path = str(resolve(vcfg.get("clip", "@work/models/clip/ViT-B-32.pt")))
        out_path = Path(resolve(args.out or vcfg.get("probe", "@work/models/helmet_probe.npz")))
        enc = ClipProbeBackend(clip_path, str(out_path))
        enc.load_encoder()
        from PIL import Image

        data, raw = {}, {}
        for split in splits:
            x, y, source = load_crops(split, args.crops_npz)
            data[split] = (unit(enc.embed([Image.fromarray(im) for im in x])), y)
            raw[split] = x
            print(split, len(y), "crops")
        device = enc.device
        res = {"encoder": "CLIP ViT-B/32 (OpenAI), frozen"}

    acc, wd, W, b = fit(*data["train"], *data["val"], device)
    probe = LinearProbe(W, b, SCALE)
    res.update({"head": "linear 512->2 on 10x unit features", "train_crops": int(len(data["train"][1])),
                "val_crops": int(len(data["val"][1])), "val_accuracy": round(acc, 3), "weight_decay": wd})
    if args.final_test:
        te, yte = data["test"]
        pred = (probe.prob_wearing(te) >= 0.5).astype(int)
        res.update({"test_crops": {"helmet": int(yte.sum()), "head": int((1 - yte).sum())},
                    "test_accuracy": round(float((pred == yte).mean()), 3),
                    "false_alarm_filter_rate": round(float((pred[yte == 1] == 1).mean()), 3),
                    "violation_confirm_rate": round(float((pred[yte == 0] == 0).mean()), 3)})
    probe.save(out_path, val_accuracy=np.float32(acc), weight_decay=np.float32(wd))
    res["head_sha256"] = sha256(out_path)                 # the head this run scored, to match the deployed file

    if enc is not None:
        # Live-path latency (PC): one crop per call through judge(), exactly as an alert is checked (eval_vlm.py
        # times the VLM the same way), on the crops being scored: test with --final-test, else val.
        import time

        timed = "test" if args.final_test else "val"
        enc._probe = probe
        bgr = [np.ascontiguousarray(im[:, :, ::-1]) for im in raw[timed][:200]]
        for im in bgr[:5]:
            enc.judge(im)                                  # warm-up (CUDA kernels, allocator)
        ms = []
        for im in bgr:
            t0 = time.perf_counter()
            enc.judge(im)                                  # returns a Python float: the GPU work is done
            ms.append((time.perf_counter() - t0) * 1000)
        ms.sort()
        gpu = None
        if enc.device == "cuda":
            import torch
            gpu = torch.cuda.get_device_name(0)
        res["latency_ms_one_crop"] = {"crops": f"{timed} ({len(ms)})", "mean": round(sum(ms) / len(ms), 1),
                                      "p95": round(ms[int(0.95 * (len(ms) - 1))], 1), "device": enc.device, "gpu": gpu}

    name = args.results_name or ("probe_train_hailo.json" if args.backend == "hailo" else "probe_train.json")
    dirs = [work_dir() / "results"]
    if args.backend == "pc" and args.final_test:
        dirs.append(ROOT / "docs" / "results")             # the reported PC numbers; never a chip number
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps(res, indent=1))
    print("saved", out_path)


if __name__ == "__main__":
    main()
