"""Per-class check of the gate's vest probe on the val crops (scripts/build_vest_crops.py), and a picture of the
crops it gets wrong.  Val only: the scored test is the team's own photos (scored once, never used to pick a setting).

    python scripts/eval_vest_probe.py [--probe @work/models/vest_probe.npz] [--crops @work/results/vest_crops_trainval.npz]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __name__ == "__main__":
    try:
        import torch  # noqa: F401  (before sayguard, as in scripts/train_probe.py)
    except ImportError:
        pass

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sayguard.config import load_config, resolve  # noqa: E402
from sayguard.verify import ClipProbeBackend, LinearProbe  # noqa: E402


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", default="@work/models/vest_probe.npz")
    ap.add_argument("--crops", default="@work/results/vest_crops_trainval.npz")
    ap.add_argument("--errors", default="@work/results/vest_probe_val_errors.png")
    a = ap.parse_args(argv)
    vcfg = load_config().get("verifier", {})
    enc = ClipProbeBackend(str(resolve(vcfg.get("clip", "@work/models/clip/ViT-B-32.pt"))), str(resolve(a.probe)))
    enc.load_encoder()
    probe = LinearProbe.load(resolve(a.probe))
    with np.load(resolve(a.crops)) as z:
        x, y = z["val_x"], z["val_y"]
    p = probe.prob_wearing(enc.embed([Image.fromarray(im) for im in x]))
    pred = (p >= 0.5).astype(int)
    res = {"val_crops": int(len(y)),
           "vest_kept_as_vest": f"{int(((pred == 1) & (y == 1)).sum())}/{int((y == 1).sum())}",
           "no_vest_kept_as_no_vest": f"{int(((pred == 0) & (y == 0)).sum())}/{int((y == 0).sum())}",
           "no_vest_called_vest (would pass the gate)": int(((pred == 1) & (y == 0)).sum()),
           "vest_called_no_vest (would be stopped)": int(((pred == 0) & (y == 1)).sum())}
    for t in (0.3, 0.5, 0.7, 0.8, 0.9):
        q = (p >= t).astype(int)
        res[f"at p>={t}: no_vest passed / vest stopped"] = (f"{int(((q == 1) & (y == 0)).sum())} / "
                                                         f"{int(((q == 0) & (y == 1)).sum())}")
    print(json.dumps(res, indent=1, ensure_ascii=False))
    wrong = np.flatnonzero(pred != y)
    if len(wrong):
        s, cols = 160, 8
        rows = (len(wrong) + cols - 1) // cols
        m = Image.new("RGB", (cols * s, rows * (s + 18)), (20, 20, 20))
        d = ImageDraw.Draw(m)
        for k, i in enumerate(wrong):
            r, c = divmod(k, cols)
            m.paste(Image.fromarray(x[i]).resize((s, s)), (c * s, r * (s + 18) + 18))
            d.text((c * s + 4, r * (s + 18) + 3), f"label {'vest' if y[i] else 'none'}  p={p[i]:.2f}",
                   fill=(255, 255, 0))
        out = Path(resolve(a.errors))
        m.save(out)
        print("errors:", out)


if __name__ == "__main__":
    main()
