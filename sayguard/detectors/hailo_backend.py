"""UGen300 backend (Stage II): the same YOLOv8s compiled to a HEF for Hailo-10H,
run through HailoRT's InferModel API via ChipSession.

The HEFs come from hailo/build_helmet.py (hard hats, 2 classes) and hailo/build_site.py (warehouse,
6 classes), both Hailo Dataflow Compiler 5.4 with the Hailo Model Zoo yolov8s recipe: the network
runs on the chip in INT8; the box decoding and
per-class NMS (score >= 0.2, IoU 0.7, <= 100 boxes per class) are embedded in the HEF and run
by HailoRT on the host CPU (`nms_postprocess(..., engine=cpu)`), as in the Model Zoo build.

Runs on a UGen300 USB with HailoRT 5.3.2 on Windows. Only one process can hold the chip at a time,
and ChipSession manages the shared VDevice with reference counting.
"""
from __future__ import annotations

import logging
import math
import os
import threading
import time
import weakref

import cv2
import numpy as np

from .. import codes
from ..chip_session import (
    ChipRunError,
    ChipUnavailable,
    classify,
    get_session,
    _Status,
    LOADING_WINDOW_S,
    MAX_TIMEOUTS,
)
from ..types import Detection

log = logging.getLogger("sayguard.hailo")

LABELS = ["helmet", "head"]
CROSS_CLASS_IOU = 0.6     # helmet and head boxes overlapping this much are the same head
SITE_CROSS_CLASS_IOU = 0.7    # the PC's class-agnostic NMS at Ultralytics' default IoU


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    iw = min(a[2], b[2]) - max(a[0], b[0])
    ih = min(a[3], b[3]) - max(a[1], b[1])
    if iw <= 0 or ih <= 0:
        return 0.0
    inter = iw * ih
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def merge_cross_class(dets: list[Detection], iou_thr: float = CROSS_CLASS_IOU) -> list[Detection]:
    """Keep only the higher-scoring box where boxes of different classes cover the same object.

    The HEF's NMS is per class, so an ambiguous head can come out as both 'helmet' and
    'head'; the tracker would make two people of it (the PC backend uses agnostic NMS for
    the same reason)."""
    kept: list[Detection] = []
    for d in sorted(dets, key=lambda x: x.conf, reverse=True):
        if all(k.label == d.label or _iou(k.xyxy, d.xyxy) <= iou_thr for k in kept):
            kept.append(d)
    return kept


class HailoDetector:
    def __init__(
        self,
        hef_path: str,
        conf: float = 0.35,
        batch_size: int = 8,
        labels: list[str] | None = None,
        timeout_ms: int = 10000,
        group_id: str | None = None,
    ):
        """labels: the HEF's class names in order (default: the hard-hat model's helmet/head)."""
        self.hef_path = hef_path
        self.conf = conf
        self.batch_size = batch_size
        self.timeout_ms = timeout_ms
        self.group_id = group_id
        self.labels = list(labels) if labels else list(LABELS)
        self.ppe = self.labels == LABELS
        self.merge_iou = CROSS_CLASS_IOU if self.ppe else SITE_CROSS_CLASS_IOU
        self.name = f"YOLOv8s-{'helmet' if self.ppe else 'site'} (HailoRT, Hailo-10H, batch {batch_size})"
        self.h = self.w = 0
        self._lock = threading.RLock()
        self._closed = False
        self._missing_st: _Status | None = None
        self._last_logged_st: tuple[str, str | None] | None = None

        try:
            from hailo_platform import FormatType, HailoSchedulingAlgorithm, VDevice
        except Exception as e:
            if not isinstance(e, (ImportError, AttributeError, TypeError)):
                # not a missing wheel (OSError "DLL load failed", say): the constructor does not fail on a missing or
                # broken chip stack (INTERFACES section 8). The session imports it again when it opens the chip
                # and reports the same error as a status, and it tries again.
                e = None
            if e is not None:
                err = e if isinstance(e, ImportError) else ImportError(str(e))
                st = classify(err, loading_window=False)
                self._missing_st = _Status(*st, None, detail=str(err))
                self._log_st(self._missing_st)
                self._handle = None
                self._finalizer = None
                return

        if not os.path.isfile(self.hef_path):
            exc = FileNotFoundError(f"HEF not found: {self.hef_path}")
            st = classify(exc, loading_window=False)
            self._missing_st = _Status(*st, None, detail=str(exc))
            self._log_st(self._missing_st)
            self._handle = None
            self._finalizer = None
        else:
            self_ref = weakref.ref(self)

            def _build(vdevice):
                d = self_ref()
                if d is None:
                    raise RuntimeError("detector is gone")
                return d._build_impl(vdevice)

            def _release(built):
                if built is not None:
                    model, configured = built
                    configured.__exit__(None, None, None)

            session = get_session(group_id=self.group_id)
            self._handle = session.attach("detector", _build, _release)
            self._finalizer = weakref.finalize(self, self._handle.close)
            if self._handle._build_st.code != codes.OK:
                self._log_st(self._handle._build_st)
            elif session._st.code != codes.OK and session._st.code != codes.DISABLED:
                self._log_st(session._st)

    def _log_if_unavailable(self, error: BaseException) -> None:
        """After a failed run: the first timeouts leave the session ok, and then there is nothing to report."""
        if self._st.code != codes.OK:
            self._log_st(self._st)

    def _log_st(self, st: _Status) -> None:
        key = (st.code, st.error)
        if key != self._last_logged_st:
            self._last_logged_st = key
            log.warning("detector unavailable (%s): %s", st.code, getattr(st, "detail", None) or st.error)

    def _build_impl(self, vdevice):
        from hailo_platform import FormatType

        if not os.path.isfile(self.hef_path):
            raise FileNotFoundError(f"HEF not found: {self.hef_path}")
        model = vdevice.create_infer_model(self.hef_path)
        model.set_batch_size(self.batch_size)
        model.output().set_format_type(FormatType.FLOAT32)
        configured = model.configure()
        self.h, self.w = model.input().shape[:2]
        return model, configured

    @property
    def _st(self) -> _Status:
        if self._closed:
            return _Status(codes.DISABLED, None, None, None)
        if self._missing_st is not None:
            return self._missing_st
        if self._handle is not None and self._handle._build_st.code != codes.OK:
            return self._handle._build_st
        if self._handle is not None:
            return self._handle._session._st
        return _Status(codes.DISABLED, None, None, None)

    @property
    def _next_open(self) -> float:
        if self._missing_st is not None or self._closed or self._handle is None:
            return math.inf
        h = self._handle
        retry_model = 0.0
        if h._built is None and h._build_st.code not in (codes.OK, codes.NO_MODEL, codes.NO_RUNTIME):
            retry_model = h._next_build          # a model the chip refused is tried again at this time, not sooner
        return max(h._session._next_open, retry_model)

    def _letterbox(self, img: np.ndarray) -> tuple[np.ndarray, float, int, int]:
        H, W = img.shape[:2]
        s = min(self.w / W, self.h / H)
        nw, nh = int(round(W * s)), int(round(H * s))
        canvas = np.full((self.h, self.w, 3), 114, np.uint8)
        dx, dy = (self.w - nw) // 2, (self.h - nh) // 2
        canvas[dy : dy + nh, dx : dx + nw] = cv2.resize(img, (nw, nh))
        return cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB), s, dx, dy

    def infer(self, frames: list[np.ndarray]) -> list[list[Detection]]:
        if not frames:
            return []
        with self._lock:
            if self._closed:
                raise RuntimeError("detector is closed")
            if self._missing_st is not None:
                raise RuntimeError(self._missing_st.error or "HEF not found")
            try:
                # Handle.run tells the session about a chip failure only after the frame that held the model is
                # gone (docs/INTERFACES.md section 8: a reference left behind resets the device when released).
                out = self._handle.run(lambda model: self._infer_on_chip(model, frames),
                                       after_failed=self._log_if_unavailable)
                if self._last_logged_st is not None:
                    log.info("chip is back")
                    self._last_logged_st = None
                return out
            except ChipUnavailable as e:
                self._log_st(self._st)
                raise RuntimeError(e.message or "UGen300 not available")

    def _infer_on_chip(self, model_and_configured, frames: list[np.ndarray]):
        """The detections of `frames`. Only errors of the chip call itself (the bindings, the job, reading the
        result) are raised as ChipRunError, that is, reported as a chip fault; a failure to decode what came back
        is not a chip fault."""
        model, configured = model_and_configured
        self.h, self.w = model.input().shape[:2]
        out: list[list[Detection]] = []
        for i in range(0, len(frames), self.batch_size):
            chunk = frames[i : i + self.batch_size]
            # Only what talks to the chip is inside the try: a frame cv2 cannot resize, or an output _decode
            # cannot read, is a bug in the frame or in the code, and closing and reopening the chip for it on
            # every frame would only hide it. Everything that does touch the chip (the bindings, the run, the
            # read of the result) counts as a failure of the chip, so status() cannot go on saying "ok".
            shaped = [self._letterbox(f) for f in chunk]
            metas, bindings, buffers = [], [], []
            try:
                for f, (x, s, dx, dy) in zip(chunk, shaped):
                    b = configured.create_bindings()
                    b.input().set_buffer(np.ascontiguousarray(x))
                    # NaN until the chip writes it; see _run_chunk for when that still shows a missing output
                    buf = np.full(model.output().shape, np.nan, dtype=np.float32)
                    b.output().set_buffer(buf)
                    bindings.append(b)
                    buffers.append(buf)
                    metas.append((s, dx, dy, f.shape[1], f.shape[0]))
                self._run_chunk(configured, bindings, buffers)
                results = [b.output().get_buffer() for b in bindings]
            except Exception as e:
                raise ChipRunError(e) from e
            for result, m in zip(results, metas):
                out.append(self._decode(result, *m))
        return out

    def _run_chunk(self, configured, bindings: list, buffers: list[np.ndarray]) -> None:
        """Run one batch on the chip and raise unless the chip really did it.

        Not `configured.run()`: in HailoRT 5.3 that is `run_async(bindings)` with no callback followed by
        `job.wait(timeout)`, and the error code a failed job hands to the callback is dropped when there is no
        callback. Nothing in the Python and binding code (public v5.3.0 pyhailort.py and infer_model_api.cpp,
        also v5.4.0 and v5.5.0) makes `wait()` raise for a failed job, only for its own timeout. The installed
        5.3.2 was not read and none of this is reproduced on the chip yet. `wait()` returns only once the
        callback has run, so what the callback saw can be read right after it. In the worst case `wait()`
        takes twice `timeout_ms` (the job, then the callback), with the lock held.

        What stops a failed job is the error the callback reports. The NaN check below never fires on its own
        for our NMS_BY_CLASS output, on any of 5.3, 5.4 and 5.5: the binding runs the job on a separate buffer
        and copies it into ours when the job ends, which overwrites the NaN (5.3 and 5.4 copy zeros after a
        failure and the whole block after a success; 5.5.0 copies only after a success, but a failed job still
        reports its error to the callback first). So a job that "succeeded" without writing cannot be told from
        "no detections" there. The NaN check is only a guard against a future binding that reports success
        without writing."""
        seen: list = []

        def on_done(completion_info) -> None:      # runs on a HailoRT thread; keep it to this
            seen.append(completion_info.exception)    # None when the job succeeded

        configured.run_async(bindings, on_done).wait(self.timeout_ms)      # HailoRTTimeout if it takes longer
        if not seen:      # wait() already raised HailoRTTimeout if the callback had not run; kept for API changes
            raise RuntimeError("HailoRT finished the job without reporting how it went")
        if seen[0] is not None:
            raise seen.pop()      # not seen[0]: the list would keep the exception, and this frame, until a GC run
        # Only a guard against a binding that reports success without writing anything: on 5.3 to 5.5 the error
        # was raised above and a success has overwritten the whole buffer, NaN included
        if any(b.size and np.isnan(b).all() for b in buffers):
            raise RuntimeError("HailoRT reported success but wrote no output")

    def _decode(self, nms_out, s: float, dx: int, dy: int, W: int, H: int) -> list[Detection]:
        dets = []
        for cls, boxes in enumerate(nms_out):
            for y1, x1, y2, x2, score in np.asarray(boxes).reshape(-1, 5):
                if score < self.conf or cls >= len(self.labels):
                    continue
                X1, X2 = max(0.0, (x1 * self.w - dx) / s), min(float(W), (x2 * self.w - dx) / s)
                Y1, Y2 = max(0.0, (y1 * self.h - dy) / s), min(float(H), (y2 * self.h - dy) / s)
                if X2 > X1 and Y2 > Y1:
                    dets.append(
                        Detection(
                            (float(X1), float(Y1), float(X2), float(Y2)),
                            self.labels[cls],
                            float(score),
                        )
                    )
        return merge_cross_class(dets, self.merge_iou) if self.merge_iou else dets

    def status(self) -> dict:
        """{"ok", "code", "error", "retry_in_s"}, plus "holder" while busy."""
        st = self._st
        code, error, held = st.code, st.error, st.holder
        if getattr(st, "expiry", None) is not None and time.monotonic() > st.expiry[0]:
            code, error, held = st.expiry[1:]
        retry = None
        next_open = self._next_open
        if error and next_open != math.inf:
            retry = round(max(0.0, next_open - time.monotonic()))
        s = {"ok": code in codes.USABLE, "code": code, "error": error, "retry_in_s": retry}
        if code == codes.BUSY and held:
            s["holder"] = dict(held)
        return s

    def retry_while_idle(self) -> None:
        with self._lock:
            if not self._closed and self._handle is not None:
                self._handle.retry_while_idle()

    def wait_ready(self, seconds: float) -> bool:
        """For scripts: give a chip that is coming back after a reset a moment before giving up."""
        if self._closed or self._missing_st is not None or self._handle is None:
            return False
        return self._handle.wait_ready(seconds)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._handle is not None:
                self._handle.close()
