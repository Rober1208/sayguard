"""Torso crops for the gate's reflective-vest check: vest (1) or no vest (0), from the Construction-PPE dataset.

The gate (12/19 demo) asks the CLIP probe "is this person wearing a high-visibility vest?" on a crop of the torso
alone.  The head is left out on purpose: on building sites the people in vests mostly wear hard hats too, and a
crop with the head in it lets the probe learn "hard hat" instead of "vest" (then a hard hat without a vest passes).

Source: Ultralytics Construction-PPE (CC BY 4.0, https://docs.ultralytics.com/datasets/detect/construction-ppe),
unpacked under @work/datasets/construction_ppe (YOLO layout: images/{train,val}, labels/{train,val}).  Its "vest"
and "no_vest" boxes cover the torso, so each box gives one crop: grown by --pad, cut out and centred on a grey square
(the next person stays out), resized to 224 x 224 by sayguard.gate.letterbox_square, the function the gate uses
at run time.

Only train and val come from here (scripts/train_probe.py --crops-npz refuses test crops): the scored test is the
team's own photos of the demo vests, taken once (scored once, never used to pick a setting).

    python scripts/build_vest_crops.py                       # -> @work/results/vest_crops_trainval.npz
    python scripts/train_probe.py --crops-npz <that file> --out @work/models/vest_probe.npz
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sayguard.config import resolve  # noqa: E402
from sayguard.gate import letterbox_square  # noqa: E402

# construction-ppe.yaml (Ultralytics, November 2026)
NAMES = ["helmet", "gloves", "vest", "boots", "goggles", "Person", "no_helmet", "no_goggle", "no_gloves",
         "no_boots", "forklift", "no_vest"]
SIZE = 224


def split_crops(root: Path, split: str, pad: float, min_px: int) -> tuple[list[np.ndarray], list[int], dict]:
    vest, no_vest = NAMES.index("vest"), NAMES.index("no_vest")
    xs, ys = [], []
    seen = {"images": 0, "vest": 0, "no_vest": 0, "too_small": 0}
    for lab in sorted((root / "labels" / split).glob("*.txt")):
        rows = [r.split() for r in lab.read_text(encoding="utf-8").splitlines() if r.strip()]
        boxes = [(int(float(r[0])), *map(float, r[1:5])) for r in rows if len(r) >= 5]
        boxes = [b for b in boxes if b[0] in (vest, no_vest)]
        if not boxes:
            continue
        img_path = next((p for ext in (".jpg", ".jpeg", ".png", ".JPG", ".PNG")
                         if (p := root / "images" / split / (lab.stem + ext)).is_file()), None)
        if img_path is None:
            continue
        with Image.open(img_path) as im:
            rgb = np.asarray(im.convert("RGB"))
        seen["images"] += 1
        H, W = rgb.shape[:2]
        for c, cx, cy, w, h in boxes:
            x0, y0, x1, y1 = (cx - w / 2) * W, (cy - h / 2) * H, (cx + w / 2) * W, (cy + h / 2) * H
            if min(x1 - x0, y1 - y0) < min_px:
                seen["too_small"] += 1
                continue
            xs.append(letterbox_square(rgb, (x0, y0, x1, y1), pad, SIZE))
            ys.append(1 if c == vest else 0)
            seen["vest" if c == vest else "no_vest"] += 1
    return xs, ys, seen


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Torso crops (vest / no vest) for the gate's CLIP probe.")
    ap.add_argument("--data", default="@work/datasets/construction_ppe", help="dataset root (YOLO layout)")
    ap.add_argument("--out", default="@work/results/vest_crops_trainval.npz")
    ap.add_argument("--pad", type=float, default=0.15, help="grow the box by this fraction before squaring")
    ap.add_argument("--min-px", type=int, default=24, help="skip boxes whose shorter side is below this")
    ap.add_argument("--no-balance", action="store_true",
                    help="keep train as it is (about 3.4 vests per no-vest); by default the vest crops are sampled "
                         "down to the no-vest count, so the head does not learn to lean to 'vest' (the costly "
                         "mistake at a gate)")
    a = ap.parse_args(argv)
    root, out = Path(resolve(a.data)), Path(resolve(a.out))
    arrays, report = {}, {"source": str(root), "pad": a.pad, "min_px": a.min_px, "size": SIZE,
                          "train_balanced": not a.no_balance}
    for split in ("train", "val"):
        xs, ys, seen = split_crops(root, split, a.pad, a.min_px)
        if not xs:
            raise SystemExit(f"no vest / no_vest boxes under {root / 'labels' / split}")
        if split == "train" and not a.no_balance:
            y = np.asarray(ys)
            pos, neg = np.flatnonzero(y == 1), np.flatnonzero(y == 0)
            n = min(len(pos), len(neg))
            rng = np.random.default_rng(0)
            keep = np.sort(np.concatenate([rng.choice(pos, n, replace=False), rng.choice(neg, n, replace=False)]))
            xs, ys = [xs[i] for i in keep], [ys[i] for i in keep]
            seen["kept_per_class"] = int(n)
        arrays[f"{split}_x"] = np.stack(xs)
        arrays[f"{split}_y"] = np.asarray(ys, np.int64)
        report[split] = seen
        print(split, json.dumps(seen))
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez(out, **arrays)
    out.with_suffix(".json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print("wrote", out, {k: v.shape for k, v in arrays.items()})


if __name__ == "__main__":
    main()
