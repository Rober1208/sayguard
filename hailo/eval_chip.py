"""Accuracy of a HEF on the real chip, through the same HailoDetector the server uses, with the
evaluator of hailo/eval_same_nms.py: the validation split only, score >= 0.2 as compiled into the HEF.

  per_class  boxes as the HEF returns them: compare with the emulator's "quantized" figures
  merged     after the cross-class merge, which is what the pipeline receives

Written to @work/results only, not docs/results: these are working figures, not published ones.

    python hailo/eval_chip.py site [--hef site_yolov8s_r544.hef] [--limit N]
    python hailo/eval_chip.py helmet
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hailo"))
from sayguard.config import work_dir  # noqa: E402
from sayguard.detectors.hailo_backend import HailoDetector, merge_cross_class  # noqa: E402
from yolo_eval import coco_eval, load_yolo_split  # noqa: E402

MODELS = {
    "site": {"names": ["person", "forklift", "pallet_truck", "transporter", "mobile_robot", "humanoid_robot"],
             "split": "site_v3", "hef": "site_yolov8s.hef"},
    "helmet": {"names": ["helmet", "head"], "split": "helmet", "hef": "helmet_yolov8s.hef"},
}
SCORE_TH = 0.2


def to_coco(dets, image_id: int, names: list[str]) -> list[dict]:
    return [{"image_id": image_id, "category_id": names.index(d.label), "score": d.conf,
             "bbox": [d.xyxy[0], d.xyxy[1], d.xyxy[2] - d.xyxy[0], d.xyxy[3] - d.xyxy[1]]} for d in dets]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("model", choices=list(MODELS))
    ap.add_argument("--hef", help="file name in @work/models (default: the model's HEF)")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--batch", type=int, default=8)
    a = ap.parse_args()
    m = MODELS[a.model]
    hef = a.hef or m["hef"]
    data = work_dir() / "datasets" / m["split"]
    paths, gt = load_yolo_split(data / "images" / "val", data / "labels" / "val", m["names"], a.limit)
    if not paths:
        raise SystemExit(f"no validation images in {data}")

    det = HailoDetector(str(work_dir() / "models" / hef), conf=SCORE_TH, batch_size=a.batch, labels=m["names"])
    if not det.wait_ready(15):
        raise SystemExit(det.status()["error"])
    keep_iou, det.merge_iou = det.merge_iou, None
    raw, merged, infer_s = [], [], 0.0
    t_all = time.time()
    for i in range(0, len(paths), a.batch):
        group = paths[i:i + a.batch]
        frames = [cv2.imread(str(p)) for p in group]
        t0 = time.perf_counter()
        results = det.infer(frames)
        infer_s += time.perf_counter() - t0
        for k, dets in enumerate(results):
            raw += to_coco(dets, i + k, m["names"])
            merged += to_coco(merge_cross_class(dets, keep_iou), i + k, m["names"])
    det.close()

    out = {"model": a.model, "hef": hef, "images": len(paths), "instances": len(gt["annotations"]),
           "split": "val", "input_hw": [det.h, det.w], "batch": a.batch, "merge_iou": keep_iou,
           "per_class": coco_eval(gt, raw, m["names"]), "merged": coco_eval(gt, merged, m["names"]),
           "infer_fps": round(len(paths) / infer_s, 1), "seconds": round(time.time() - t_all, 1)}
    print(json.dumps(out, indent=1))
    d = work_dir() / "results"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"chip_{Path(hef).stem}.json").write_text(json.dumps(out, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
