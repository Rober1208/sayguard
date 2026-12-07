"""Gate access control (12/19 demo, captain 12/5): who is at the door, and are they wearing a hard hat and a
reflective vest?

One camera (the webcam, cam13) looks at the door.  Per frame:

  1. faces    SCRFD-2.5G finds faces and their five landmarks (eyes, nose tip, mouth corners);
  2. who      each face is aligned to ArcFace's 112 x 112 template and turned into a 512-d unit vector; the
              registered person with the highest cosine similarity is the match if it reaches the threshold,
              else the face is "not registered" (open set: strangers are rejected, never forced onto a name);
  3. gear     hard hat: the hard-hat detector's box on that head (it runs on every camera anyway), or, when it
              has no box there, the hard-hat probe (sayguard.verify, the one that double-checks alerts) on a head
              crop; vest: the vest probe (scripts/build_vest_crops.py, scripts/train_probe.py) on a torso crop.
              Both probes are the CLIP image encoder plus a 2 x 512 head;
  4. decision GateJudge pools about a second of frames before it says anything, then gives one decision per
              visit: "pass" (registered, hard hat and vest), "gear" (registered, something missing) or
              "unknown" (not registered), and stays quiet until that face has left.

GateWorker runs this beside the pipeline: Pipeline hands it the door camera's frames and hard-hat boxes, it looks
at most `rate_hz` times a second and only while the detector sees a head there (each look costs the UGen300 about
a detector batch of its own), and a decision becomes an event in the alert list (extra["gate"] carries who and
what is missing; the dashboard shows it as a card).  Models: the Hailo Model Zoo's scrfd_2.5g and
arcface_mobilefacenet HEFs on the UGen300 (backend hailo), or their ONNX files on the CPU (backend pc).  The
InsightFace weights are for non-commercial research only.  The registered people (names, photos, face vectors)
live under @work/gate, never in the repository: they are the team's own faces.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

# ArcFace's 112 x 112 template for the five landmarks (left eye, right eye, nose tip, left and right mouth corner)
ARCFACE_DST = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                        [41.5493, 92.3655], [70.7299, 92.2041]], np.float32)
GREY = (123, 117, 104)          # CLIP's mean colour (0.481, 0.458, 0.408): the letterbox of the vest crops
SCRFD_SIZE = 640
SCRFD_STRIDES = (8, 16, 32)
SCRFD_ANCHORS = 2


@dataclass
class Face:
    box: tuple[float, float, float, float]          # x0, y0, x1, y1 in frame pixels
    score: float
    kps: np.ndarray                                  # (5, 2) in frame pixels

    @property
    def width(self) -> float:
        return self.box[2] - self.box[0]


# -- geometry --------------------------------------------------------------------------------------------------

def clip_box(box, w: int, h: int) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    return (int(max(0, math.floor(x0))), int(max(0, math.floor(y0))),
            int(min(w, math.ceil(x1))), int(min(h, math.ceil(y1))))


def head_box(face: Face) -> tuple[float, float, float, float]:
    """The box the hard-hat dataset draws (hard hat or bare head, top of the head to the chin), from a face box:
    SCRFD's box runs from the forehead to the chin, so the top goes up by about half a face for the hat."""
    x0, y0, x1, y1 = face.box
    w, h = x1 - x0, y1 - y0
    return (x0 - 0.15 * w, y0 - 0.55 * h, x1 + 0.15 * w, y1)


def alert_crop_box(box, w: int, h: int) -> tuple[int, int, int, int]:
    """scripts/eval_vlm.alert_crop's expansion (head box -> head and shoulders), the crops the hard-hat probe was
    trained on."""
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    return clip_box((x1 - 1.0 * bw, y1 - 0.6 * bh, x2 + 1.0 * bw, y2 + 2.0 * bh), w, h)


def torso_box(face: Face) -> tuple[float, float, float, float]:
    """Shoulders to waist below a face looking at the camera: about three faces wide, starting a third of a face
    under the chin and three faces tall (where a vest sits; the vest probe was trained on vest boxes)."""
    x0, y0, x1, y1 = face.box
    w, h = x1 - x0, y1 - y0
    cx = (x0 + x1) / 2
    return (cx - 1.6 * w, y1 + 0.3 * h, cx + 1.6 * w, y1 + 3.3 * h)


def letterbox_square(img_rgb: np.ndarray, box, pad: float = 0.15, size: int = 224) -> np.ndarray:
    """The box grown by pad, cut out and centred on a grey square, size x size RGB (scripts/build_vest_crops.py
    makes its training crops with the same function)."""
    from PIL import Image

    H, W = img_rgb.shape[:2]
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    x0, y0, x1, y1 = x0 - bw * pad / 2, y0 - bh * pad / 2, x1 + bw * pad / 2, y1 + bh * pad / 2
    left, top = int(round(x0)), int(round(y0))
    cw, ch = max(1, int(round(x1 - x0))), max(1, int(round(y1 - y0)))
    s = max(cw, ch)
    canvas = Image.new("RGB", (s, s), GREY)
    l2, t2, r2, b2 = max(0, left), max(0, top), min(W, left + cw), min(H, top + ch)
    if r2 > l2 and b2 > t2:
        canvas.paste(Image.fromarray(img_rgb[t2:b2, l2:r2]), ((s - cw) // 2 + (l2 - left), (s - ch) // 2 + (t2 - top)))
    return np.asarray(canvas.resize((size, size), Image.BILINEAR), np.uint8)


def align_face(frame_bgr: np.ndarray, kps: np.ndarray, size: int = 112) -> np.ndarray:
    """The face warped onto ArcFace's template by a similarity transform (rotation, scale, shift): 112 x 112 BGR."""
    import cv2

    m, _ = cv2.estimateAffinePartial2D(np.asarray(kps, np.float32), ARCFACE_DST * (size / 112.0), method=cv2.LMEDS)
    if m is None:                                    # degenerate landmarks: no transform; the caller skips the face
        raise ValueError("cannot align these landmarks")
    return cv2.warpAffine(frame_bgr, m, (size, size), borderValue=0)


# -- SCRFD decoding --------------------------------------------------------------------------------------------

def _anchor_centres(stride: int, size: int = SCRFD_SIZE) -> np.ndarray:
    n = size // stride
    ys, xs = np.mgrid[:n, :n]
    c = np.stack([xs, ys], -1).reshape(-1, 2).astype(np.float32) * stride
    return np.repeat(c, SCRFD_ANCHORS, axis=0)       # SCRFD lays its two anchors per cell next to each other


def nms(boxes: np.ndarray, scores: np.ndarray, iou: float) -> list[int]:
    order, keep = scores.argsort()[::-1], []
    x0, y0, x1, y1 = boxes.T
    area = (x1 - x0) * (y1 - y0)
    while order.size:
        i = order[0]
        keep.append(int(i))
        xx0, yy0 = np.maximum(x0[i], x0[order[1:]]), np.maximum(y0[i], y0[order[1:]])
        xx1, yy1 = np.minimum(x1[i], x1[order[1:]]), np.minimum(y1[i], y1[order[1:]])
        inter = np.maximum(0, xx1 - xx0) * np.maximum(0, yy1 - yy0)
        order = order[1:][inter / (area[i] + area[order[1:]] - inter + 1e-9) <= iou]
    return keep


def scrfd_decode(scores: list[np.ndarray], bboxes: list[np.ndarray], kpss: list[np.ndarray], scale: float,
                 threshold: float = 0.5, iou: float = 0.4) -> list[Face]:
    """SCRFD's outputs, per stride 8, 16, 32: scores (N,) after the sigmoid, box distances (N, 4) and landmark
    offsets (N, 10), both in stride units; scale = letterboxed input / frame.  Faces in frame pixels, best first."""
    allb, alls, allk = [], [], []
    for stride, s, b, k in zip(SCRFD_STRIDES, scores, bboxes, kpss):
        s, b, k = np.asarray(s).reshape(-1), np.asarray(b).reshape(-1, 4), np.asarray(k).reshape(-1, 10)
        c = _anchor_centres(stride)
        keep = np.flatnonzero(s >= threshold)
        if not keep.size:
            continue
        c, d, o = c[keep], b[keep] * stride, k[keep].reshape(-1, 5, 2) * stride
        allb.append(np.concatenate([c - d[:, :2], c + d[:, 2:]], 1))
        alls.append(s[keep])
        allk.append(o + c[:, None, :])
    if not allb:
        return []
    boxes, sc, kp = np.concatenate(allb) / scale, np.concatenate(alls), np.concatenate(allk) / scale
    return [Face(tuple(float(v) for v in boxes[i]), float(sc[i]), kp[i]) for i in nms(boxes, sc, iou)]


def letterbox_input(frame_bgr: np.ndarray, size: int = SCRFD_SIZE) -> tuple[np.ndarray, float]:
    """The frame scaled to fit size x size (top left, zero padding, as insightface does): RGB uint8 and the scale."""
    import cv2

    h, w = frame_bgr.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    out = np.zeros((size, size, 3), np.uint8)
    out[:nh, :nw] = cv2.cvtColor(cv2.resize(frame_bgr, (nw, nh)), cv2.COLOR_BGR2RGB)
    return out, scale


# -- PC backends (ONNX Runtime) --------------------------------------------------------------------------------

class ScrfdOnnx:
    """SCRFD-2.5G with landmarks (Hailo Model Zoo's scrfd_2.5g_bnkps.onnx, InsightFace weights: non-commercial
    research use only) on the CPU."""

    def __init__(self, path: str | Path):
        import onnxruntime as ort

        self.sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        self.inp = self.sess.get_inputs()[0].name
        names = [o.name for o in self.sess.get_outputs()]
        self.order = [f"{kind}_{s}" for kind in ("score", "bbox", "kps") for s in SCRFD_STRIDES]
        missing = [n for n in self.order if n not in names]
        if missing:
            raise ValueError(f"{Path(path).name}: no outputs {missing}")

    def detect(self, frame_bgr: np.ndarray, threshold: float = 0.5) -> list[Face]:
        rgb, scale = letterbox_input(frame_bgr)
        x = ((rgb.astype(np.float32) - 127.5) / 128.0).transpose(2, 0, 1)[None]
        out = dict(zip(self.order, self.sess.run(self.order, {self.inp: x})))
        return scrfd_decode([out[f"score_{s}"] for s in SCRFD_STRIDES], [out[f"bbox_{s}"] for s in SCRFD_STRIDES],
                            [out[f"kps_{s}"] for s in SCRFD_STRIDES], scale, threshold)


class ArcfaceOnnx:
    """ArcFace MobileFaceNet (Hailo Model Zoo's mbf.onnx, InsightFace weights: non-commercial research use only)
    on the CPU: aligned 112 x 112 BGR faces -> 512-d unit vectors."""

    def __init__(self, path: str | Path):
        import onnxruntime as ort

        self.sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        self.inp = self.sess.get_inputs()[0].name

    def embed(self, faces_bgr: list[np.ndarray]) -> np.ndarray:
        """One face per run: mbf.onnx flattens to a batch of one (a batch of n fails in its Gemm)."""
        if not faces_bgr:
            return np.zeros((0, 512), np.float32)
        out = []
        for f in faces_bgr:
            x = ((f[:, :, ::-1].astype(np.float32) - 127.5) / 127.5).transpose(2, 0, 1)[None]   # RGB, NCHW
            out.append(self.sess.run(None, {self.inp: x})[0].reshape(-1).astype(np.float32))
        e = np.stack(out)
        return e / np.maximum(np.linalg.norm(e, axis=1, keepdims=True), 1e-12)


# -- the registered people -------------------------------------------------------------------------------------

@dataclass
class Person:
    id: str
    name: str
    company: str = ""
    photo: str = ""                  # file name next to the gallery, for the card
    note: str = ""                   # a line for the card, such as what they like
    expires: str = ""                # the pass's last valid day, YYYY-MM-DD; shown on the card


@dataclass
class Gallery:
    people: list[Person] = field(default_factory=list)
    vectors: np.ndarray = field(default_factory=lambda: np.zeros((0, 512), np.float32))   # one unit vector each

    @classmethod
    def load(cls, folder: str | Path) -> Gallery:
        folder = Path(folder)
        meta = json.loads((folder / "people.json").read_text(encoding="utf-8"))
        with np.load(folder / "vectors.npz") as z:
            vec = z["vectors"].astype(np.float32)
        people = [Person(**p) for p in meta["people"]]
        if len(people) != len(vec):
            raise ValueError(f"{len(people)} people but {len(vec)} face vectors")
        return cls(people, vec)

    def save(self, folder: str | Path) -> None:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "people.json").write_text(json.dumps({"people": [p.__dict__ for p in self.people]},
                                                       ensure_ascii=False, indent=1), encoding="utf-8")
        np.savez(folder / "vectors.npz", vectors=self.vectors.astype(np.float32))

    def match(self, vec: np.ndarray) -> tuple[int | None, float]:
        """The best registered person and the cosine similarity; (None, best) when nobody is registered."""
        if not len(self.vectors):
            return None, -1.0
        sims = self.vectors @ np.asarray(vec, np.float32)
        i = int(sims.argmax())
        return i, float(sims[i])


def mean_vector(vectors: np.ndarray) -> np.ndarray:
    """One person's photos -> one unit vector (the mean direction)."""
    m = np.asarray(vectors, np.float32).mean(0)
    return m / max(float(np.linalg.norm(m)), 1e-12)


# -- the decision ----------------------------------------------------------------------------------------------

@dataclass
class Look:
    """One frame's view of the largest face at the door."""
    t: float
    person: int | None              # gallery index of the best match at or above the threshold, else None
    similarity: float
    helmet: float | None            # p(hard hat), None if the probe did not run on this frame
    vest: float | None              # p(vest)


@dataclass
class Decision:
    kind: str                        # "pass", "gear" (registered, something missing) or "unknown"
    person: int | None
    missing: list[str]               # "helmet", "vest"
    similarity: float
    t: float


class GateJudge:
    """Pools the looks of one visit and decides once.

    A visit starts with the first face and ends when no face has been seen for `gone_s`.  After `settle_s` of a
    visit with at least `min_looks` looks, the identity is the gallery index most looks agree on (a majority of
    the looks, else "unknown"), and each piece of gear counts as worn when the mean probability is >= 0.5.
    One decision per visit; a new visit (someone else stepping up, or the same person coming back) decides again."""

    def __init__(self, settle_s: float = 1.2, min_looks: int = 4, gone_s: float = 2.0):
        self.settle_s, self.min_looks, self.gone_s = settle_s, min_looks, gone_s
        self.looks: list[Look] = []
        self.decided = False
        self.last_seen: float | None = None

    def no_face(self, t: float) -> None:
        if self.last_seen is not None and t - self.last_seen >= self.gone_s:
            self.looks, self.decided, self.last_seen = [], False, None

    def add(self, look: Look) -> Decision | None:
        self.no_face(look.t)
        self.last_seen = look.t
        if self.decided:
            return None
        self.looks.append(look)
        if len(self.looks) < self.min_looks or look.t - self.looks[0].t < self.settle_s:
            return None
        self.decided = True
        return self.decide()

    def decide(self) -> Decision:
        votes: dict[int | None, int] = {}
        for lk in self.looks:
            votes[lk.person] = votes.get(lk.person, 0) + 1
        person, n = max(votes.items(), key=lambda kv: kv[1])
        if person is None or n * 2 <= len(self.looks):
            sims = [lk.similarity for lk in self.looks]
            return Decision("unknown", None, [], float(np.median(sims)), self.looks[-1].t)
        sims = [lk.similarity for lk in self.looks if lk.person == person]
        missing = []
        for gear in ("helmet", "vest"):
            ps = [getattr(lk, gear) for lk in self.looks if getattr(lk, gear) is not None]
            if not ps or float(np.mean(ps)) < 0.5:
                missing.append(gear)
        return Decision("gear" if missing else "pass", person, missing, float(np.median(sims)), self.looks[-1].t)


def now() -> float:
    return time.monotonic()


# -- UGen300 backends (HailoRT through sayguard.chip_session) ----------------------------------------------------

HAILO_TIMEOUT_MS = 10000


def _hailo_build(hef_path: str, input_shape: tuple[int, int, int]):
    """ChipSession build function: the HEF, batch 1, every output dequantized to float32 (as verify._clip_build)."""

    def build(vdevice):
        from hailo_platform import FormatType

        if not Path(hef_path).is_file():
            raise FileNotFoundError(f"no HEF at {hef_path}")
        model = vdevice.create_infer_model(hef_path)
        shape = tuple(model.input().shape)
        if shape != tuple(input_shape):
            raise ValueError(f"{Path(hef_path).name}: input {shape}, expected {tuple(input_shape)}")
        model.set_batch_size(1)
        for name in model.output_names:
            model.output(name).set_format_type(FormatType.FLOAT32)
        return model, model.configure()

    return build


def _hailo_release(built) -> None:
    _model, configured = built
    configured.__exit__(None, None, None)


class HailoNet:
    """One HEF on the shared VDevice: synchronous runs (run_async aborted the process on a CLIP HEF, A4), and an
    output that is not all finite counts as not written (run() reports only its own timeout)."""

    def __init__(self, user: str, hef_path: str, input_shape: tuple[int, int, int], timeout_ms: int = HAILO_TIMEOUT_MS):
        self.user, self.hef_path, self.input_shape, self.timeout_ms = user, str(hef_path), input_shape, int(timeout_ms)
        self._handle = None

    def load(self) -> None:
        if self._handle is not None:
            return
        if not Path(self.hef_path).is_file():
            raise FileNotFoundError(f"no HEF at {self.hef_path}")
        import hailo_platform  # noqa: F401  (ImportError: HailoRT is not installed)

        from .chip_session import get_session

        self._handle = get_session().attach(self.user, _hailo_build(self.hef_path, self.input_shape), _hailo_release)

    def run(self, x: np.ndarray) -> dict[str, np.ndarray]:
        if self._handle is None:
            raise RuntimeError(f"{self.user} is not loaded")
        # a copy of our own: HailoRT's set_buffer refuses a read-only array ("array is not writeable"), and the vest
        # crop is np.asarray of a PIL image, which is read-only (every look failed so on laptop 2, 12/6)
        x = np.array(x, dtype=np.uint8, order="C", copy=True)
        return self._handle.run(lambda built: self._infer(built, x))

    def _infer(self, built, x: np.ndarray) -> dict[str, np.ndarray]:
        from .chip_session import ChipRunError

        model, configured = built
        try:
            bindings = configured.create_bindings()
            bindings.input().set_buffer(x)
            outs = {}
            for name in model.output_names:
                arr = np.full(model.output(name).shape, np.nan, np.float32)
                bindings.output(name).set_buffer(arr)
                outs[name] = arr
            configured.run([bindings], self.timeout_ms)
            for name, arr in outs.items():
                if not np.isfinite(arr).all():
                    raise RuntimeError(f"HailoRT finished {Path(self.hef_path).name} without writing {name}")
        except Exception as e:
            raise ChipRunError(e) from e
        return {k: v.copy() for k, v in outs.items()}

    def close(self) -> None:
        h, self._handle = self._handle, None
        if h is not None:
            h.close()


class ScrfdHailo(HailoNet):
    """scrfd_2.5g.hef: nine outputs (H, W, C), C = 2 scores (already through the sigmoid on the chip), 8 box
    distances, 20 landmark offsets for the two anchors of each cell, in the ONNX model's order (checked against
    ScrfdOnnx on the same pictures, laptop 2, 12/5)."""

    def __init__(self, hef_path: str):
        super().__init__("gate_faces", hef_path, (SCRFD_SIZE, SCRFD_SIZE, 3))

    def detect(self, frame_bgr: np.ndarray, threshold: float = 0.5) -> list[Face]:
        x, scale = letterbox_input(frame_bgr)
        per: dict[int, dict[str, np.ndarray]] = {}
        for arr in self.run(x).values():
            h, _w, c = arr.shape
            per.setdefault(SCRFD_SIZE // h, {})[{2: "score", 8: "bbox", 20: "kps"}[c]] = arr
        return scrfd_decode([per[s]["score"] for s in SCRFD_STRIDES], [per[s]["bbox"] for s in SCRFD_STRIDES],
                            [per[s]["kps"] for s in SCRFD_STRIDES], scale, threshold)


class ArcfaceHailo(HailoNet):
    """arcface_mobilefacenet.hef: aligned 112 x 112 RGB face -> 512 (checked against ArcfaceOnnx on the same
    faces, laptop 2, 12/5)."""

    def __init__(self, hef_path: str):
        super().__init__("gate_face_id", hef_path, (112, 112, 3))

    def embed(self, faces_bgr: list[np.ndarray]) -> np.ndarray:
        out = []
        for f in faces_bgr:
            v = next(iter(self.run(f[:, :, ::-1]).values())).reshape(-1)
            out.append(v / max(float(np.linalg.norm(v)), 1e-12))
        return np.stack(out) if out else np.zeros((0, 512), np.float32)


class ClipHailo(HailoNet):
    """The CLIP image encoder HEF (the verifier's): 224 x 224 RGB -> raw 512 feature (the HEF normalises)."""

    def __init__(self, hef_path: str):
        super().__init__("gate_clip", hef_path, (224, 224, 3))

    def features(self, crops_rgb: list[np.ndarray]) -> np.ndarray:
        return np.stack([next(iter(self.run(c).values())).reshape(-1) for c in crops_rgb])


class ClipPc:
    """The same encoder in PyTorch (backend pc): 224 x 224 RGB -> raw 512 feature."""

    def __init__(self, clip_path: str):
        from .verify import ClipProbeBackend

        self._enc = ClipProbeBackend(clip_path, "")
        self._loaded = False

    def load(self) -> None:
        if not self._loaded:
            self._enc.load_encoder()
            self._loaded = True

    def features(self, crops_rgb: list[np.ndarray]) -> np.ndarray:
        from PIL import Image

        return self._enc.embed([Image.fromarray(c) for c in crops_rgb])

    def close(self) -> None:
        self._enc.unload()
        self._loaded = False


# -- gear --------------------------------------------------------------------------------------------------------

def helmet_from_detector(face: Face, heads: list[tuple[tuple, str, float]]) -> float | None:
    """1.0 / 0.0 when the hard-hat detector has a box on this face's head ("helmet" / "head"), else None.  A box
    counts when the face's centre is inside it, or it overlaps the head box above the face by a third."""
    cx, cy = (face.box[0] + face.box[2]) / 2, (face.box[1] + face.box[3]) / 2
    hb = head_box(face)
    best, best_score = None, 0.0
    for box, label, conf in heads:
        if label not in ("helmet", "head"):
            continue
        x0, y0, x1, y1 = box
        inside = x0 <= cx <= x1 and y0 <= cy <= y1
        ix = max(0.0, min(x1, hb[2]) - max(x0, hb[0])) * max(0.0, min(y1, hb[3]) - max(y0, hb[1]))
        union = (x1 - x0) * (y1 - y0) + (hb[2] - hb[0]) * (hb[3] - hb[1]) - ix
        overlap = ix / union if union > 0 else 0.0
        score = overlap + (1.0 if inside else 0.0)
        if (inside or overlap >= 0.33) and score > best_score:
            best, best_score = label, score
    return None if best is None else (1.0 if best == "helmet" else 0.0)


# -- the worker --------------------------------------------------------------------------------------------------

KIND_SEVERITY = {"pass": "low", "gear": "high", "unknown": "high"}     # web/alarm.js rings "high"
GEAR_ZH = {"helmet": "安全帽", "vest": "反光背心"}


class GateWorker:
    """The door camera's own loop (module docstring).  offer() is called by the pipeline thread for every frame of
    that camera and returns at once; the looks run here, at most rate_hz a second."""

    def __init__(self, cfg: dict, store, cam_info, resolve_path):
        g = cfg["gate"]
        self.cfg, self.store, self.cam = g, store, cam_info
        self.cam_id = cam_info.id
        self.backend = g.get("backend", "hailo")
        self.rate_hz = float(g.get("rate_hz", 3.0))
        self.threshold = float(g.get("match_threshold", 0.45))
        self.min_face_px = float(g.get("min_face_px", 60))
        self.blur_unknown = bool(cfg.get("privacy", {}).get("blur_faces", True))
        # the door camera's own tile without face blur: at a door the point is to see who it is (the captain, 12/6);
        # a stranger's face in the alert snapshot stays pixelated (blur_unknown)
        self.show_faces = bool(g.get("show_faces", False))
        self.gallery_dir = Path(resolve_path(g.get("gallery", "@work/gate")))
        m = g.get("models", {})
        r = lambda k, d: str(resolve_path(m.get(k, d)))                                  # noqa: E731
        vcfg = cfg.get("verifier") or {}
        if self.backend == "hailo":
            self.det = ScrfdHailo(r("face_detector", "@work/models/face/scrfd_2.5g_v5.5.0.hef"))
            self.arc = ArcfaceHailo(r("face_id", "@work/models/face/arcface_mobilefacenet_v5.5.0.hef"))
            self.clip = ClipHailo(r("clip", vcfg.get("hef", "@work/models/clip_vit_b_32.hef")))
        else:
            self.det = self.arc = None                   # ONNX sessions open their files: built in _load
            self._onnx_paths = (r("face_detector", "@work/models/face/scrfd_2.5g/scrfd_2.5g_bnkps.onnx"),
                                r("face_id", "@work/models/face/arcface_mobilefacenet/mbf.onnx"))
            self.clip = ClipPc(r("clip", vcfg.get("clip", "@work/models/clip/ViT-B-32.pt")))
        self.vest_probe_path = r("vest_probe", "@work/models/vest_probe_hailo.npz" if self.backend == "hailo"
                                 else "@work/models/vest_probe.npz")
        self.helmet_probe_path = r("helmet_probe", vcfg.get("probe", "@work/models/helmet_probe.npz"))
        self.judge = GateJudge(float(g.get("settle_s", 1.2)), int(g.get("min_looks", 4)), float(g.get("gone_s", 2.0)))
        self.gallery = Gallery()
        self.vest_probe = self.helmet_probe = None
        self._lock = threading.Lock()
        self._latest: tuple | None = None
        self._last_copy = 0.0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="gate", daemon=True)
        self._loaded = False
        self._error: str | None = None
        self._last: dict | None = None
        self._looks = 0

    # pipeline side
    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5.0)
        for m in (self.det, self.arc, self.clip):
            close = getattr(m, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:
                    log.exception("gate: closing a model failed")

    def offer(self, frame: np.ndarray, ts: float, heads: list[tuple[tuple, str, float]]) -> None:
        """The door camera's frame and its hard-hat boxes; copied at most rate_hz times a second."""
        t = time.monotonic()
        if t - self._last_copy < 1.0 / self.rate_hz:
            return
        self._last_copy = t
        with self._lock:
            self._latest = (frame.copy(), ts, list(heads), t)
        self._wake.set()

    def status(self) -> dict:
        return {"enabled": True, "camera": self.cam_id, "backend": self.backend, "loaded": self._loaded,
                "error": self._error, "people": [p.__dict__ for p in self.gallery.people],
                "threshold": self.threshold, "looks": self._looks, "last": self._last}

    def photo_path(self, person_id: str) -> Path | None:
        for p in self.gallery.people:
            if p.id == person_id and p.photo:
                path = self.gallery_dir / "photos" / Path(p.photo).name
                return path if path.is_file() else None
        return None

    # worker side
    def _load(self) -> None:
        from .verify import LinearProbe

        self.gallery = Gallery.load(self.gallery_dir) if (self.gallery_dir / "people.json").is_file() else Gallery()
        self.vest_probe = LinearProbe.load(self.vest_probe_path)
        self.helmet_probe = LinearProbe.load(self.helmet_probe_path) if Path(self.helmet_probe_path).is_file() else None
        if self.backend == "hailo":
            for m in (self.det, self.arc, self.clip):
                m.load()
        else:
            self.det = ScrfdOnnx(self._onnx_paths[0])
            self.arc = ArcfaceOnnx(self._onnx_paths[1])
            self.clip.load()
        self._loaded, self._error = True, None
        log.info("gate: %d registered, models on %s", len(self.gallery.people), self.backend)

    def _run(self) -> None:
        retry_at = 0.0
        while not self._stop.is_set():
            if not self._loaded:
                if time.monotonic() < retry_at:
                    self._stop.wait(1.0)
                    continue
                try:
                    self._load()
                except Exception as e:
                    self._error = f"{type(e).__name__}: {e}"
                    log.warning("gate: models not loaded (%s); trying again in 30 s", self._error)
                    retry_at = time.monotonic() + 30.0
                    continue
            self._wake.wait(0.5)
            self._wake.clear()
            with self._lock:
                item, self._latest = self._latest, None
            if item is None:
                self.judge.no_face(time.monotonic())
                continue
            try:
                self.look(*item)
            except Exception as e:
                self._error = f"{type(e).__name__}: {e}"
                log.warning("gate: look failed: %s", self._error)

    def look(self, frame: np.ndarray, ts: float, heads: list, t: float) -> Decision | None:
        """One look at the door: only while the hard-hat detector sees a head there."""
        if not heads:
            self.judge.no_face(t)
            return None
        faces = [f for f in self.det.detect(frame) if f.width >= self.min_face_px]
        if not faces:
            self.judge.no_face(t)
            return None
        face = max(faces, key=lambda f: f.width)
        vec = self.arc.embed([align_face(frame, face.kps)])[0]
        idx, sim = self.gallery.match(vec)
        person = idx if idx is not None and sim >= self.threshold else None
        rgb = frame[:, :, ::-1]
        helmet = helmet_from_detector(face, heads)
        crops = [letterbox_square(np.ascontiguousarray(rgb), torso_box(face))]
        if helmet is None and self.helmet_probe is not None:
            from .verify import clip_pixels

            H, W = frame.shape[:2]
            x0, y0, x1, y1 = alert_crop_box(head_box(face), W, H)
            if x1 - x0 > 8 and y1 - y0 > 8:
                crops.append(clip_pixels(frame[y0:y1, x0:x1]))
        feats = self.clip.features(crops)
        vest = float(self.vest_probe.prob_wearing(feats[:1])[0])
        if len(feats) > 1:
            helmet = float(self.helmet_probe.prob_wearing(feats[1:2])[0])
        self._looks += 1
        d = self.judge.add(Look(t, person, sim, helmet, vest))
        if d is not None:
            self._emit(d, frame, face, ts)
        return d

    def _emit(self, d: Decision, frame: np.ndarray, face: Face, ts: float) -> None:
        from .types import Event

        p = self.gallery.people[d.person] if d.person is not None else None
        if d.kind == "pass":
            msg = f"通過：{p.name}"
        elif d.kind == "gear":
            msg = f"裝備不全：{p.name}（缺{'、'.join(GEAR_ZH[g] for g in d.missing)}）"
        else:
            msg = "未登記人員"
        info = {"kind": d.kind, "missing": d.missing, "similarity": round(d.similarity, 3),
                "person": ({"id": p.id, "name": p.name, "company": p.company, "photo": bool(p.photo), "note": p.note,
                            "expires": p.expires} if p else None)}
        ev = Event(id=uuid.uuid4().hex[:12], ts=ts, cam_id=self.cam_id, cam_name=self.cam.name, zone=self.cam.zone,
                   rule_id=f"gate_{d.kind}", rule_name="門口管制", rule_type="gate", severity=KIND_SEVERITY[d.kind],
                   message=msg, box=tuple(int(v) for v in face.box), extra={"gate": info})
        try:
            ev.snapshot = self._snapshot(ev, frame, face, d.kind == "unknown" and self.blur_unknown)
        except Exception:
            log.exception("gate: no snapshot for %s", ev.id)
        self.store.add(ev)
        self._last = {"id": ev.id, "ts": ts, **info}
        log.info("GATE %s %s", d.kind, msg)

    def _snapshot(self, ev, frame: np.ndarray, face: Face, blur: bool) -> str:
        """Head to waist around the face, 480 px wide; the face pixelated for someone not registered."""
        import cv2

        from .privacy import pixelate

        H, W = frame.shape[:2]
        x0, y0, x1, y1 = face.box
        w, h = x1 - x0, y1 - y0
        box = clip_box((x0 - 1.8 * w, y0 - 1.0 * h, x1 + 1.8 * w, y1 + 3.5 * h), W, H)
        img = frame.copy()
        if blur:
            pixelate(img, clip_box((x0 - 0.1 * w, y0 - 0.2 * h, x1 + 0.1 * w, y1 + 0.1 * h), W, H))
        img = img[box[1]:box[3], box[0]:box[2]]
        img = cv2.resize(img, (480, max(1, int(img.shape[0] * 480 / max(1, img.shape[1])))), interpolation=cv2.INTER_AREA)
        return self.store.save_snapshot(ev, img)


def make_gate(cfg: dict, store, cam_infos, resolve_path) -> GateWorker | None:
    """The worker for cfg["gate"], or None when there is no gate (or its camera is not in this configuration)."""
    g = cfg.get("gate") or {}
    if not g.get("enabled"):
        return None
    cam = next((c for c in cam_infos if c.id == g.get("camera")), None)
    if cam is None:
        log.warning("gate: camera %r is not in this configuration: no gate", g.get("camera"))
        return None
    return GateWorker(cfg, store, cam, resolve_path)
