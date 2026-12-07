"""sayguard.gate: SCRFD decoding, the crops, the gallery and the per-visit decision (no models, no chip)."""
import numpy as np
import pytest

from sayguard import gate


def _scrfd_outputs(face_cells):
    """Zero outputs for strides 8/16/32 with one high score per (stride, anchor index, distances, kps offsets)."""
    scores, bboxes, kpss = [], [], []
    for s in gate.SCRFD_STRIDES:
        n = (gate.SCRFD_SIZE // s) ** 2 * gate.SCRFD_ANCHORS
        scores.append(np.zeros(n, np.float32))
        bboxes.append(np.zeros((n, 4), np.float32))
        kpss.append(np.zeros((n, 10), np.float32))
    for stride, idx, dist, kps, score in face_cells:
        k = gate.SCRFD_STRIDES.index(stride)
        scores[k][idx], bboxes[k][idx], kpss[k][idx] = score, dist, kps
    return scores, bboxes, kpss


def test_scrfd_decode_places_a_face_from_its_anchor():
    # stride 16, cell (x=10, y=5) of a 40 x 40 grid, second anchor: index (5 * 40 + 10) * 2 + 1 -> centre (160, 80)
    idx = (5 * 40 + 10) * 2 + 1
    s, b, k = _scrfd_outputs([(16, idx, [1, 2, 3, 4], np.arange(10) / 10, 0.9)])
    faces = gate.scrfd_decode(s, b, k, scale=0.5)
    assert len(faces) == 1
    f = faces[0]
    # distances x stride: left 16, top 32, right 48, bottom 64 around (160, 80); / scale 0.5 back to the frame
    assert f.box == pytest.approx(((160 - 16) * 2, (80 - 32) * 2, (160 + 48) * 2, (80 + 64) * 2))
    assert f.kps[0] == pytest.approx(((160 + 0.0 * 16) * 2, (80 + 0.1 * 16) * 2))
    assert f.score == pytest.approx(0.9)


def test_scrfd_decode_drops_low_scores_and_overlaps():
    a = (8, 2 * (10 * 80 + 10), [2, 2, 2, 2], np.zeros(10), 0.8)
    b = (8, 2 * (10 * 80 + 10) + 1, [2, 2, 2.2, 2.2], np.zeros(10), 0.7)     # same place: suppressed
    c = (32, 0, [1, 1, 1, 1], np.zeros(10), 0.3)                            # under the threshold
    faces = gate.scrfd_decode(*_scrfd_outputs([a, b, c]), scale=1.0)
    assert [round(f.score, 1) for f in faces] == [0.8]


def test_letterbox_square_keeps_the_box_and_greys_the_rest():
    img = np.zeros((100, 200, 3), np.uint8)
    img[20:60, 50:70] = 255                                           # a white box 20 wide, 40 tall
    out = gate.letterbox_square(img, (50, 20, 70, 60), pad=0.0, size=40)
    assert out.shape == (40, 40, 3)
    assert (out[:, :10] == gate.GREY).all() and (out[:, 30:] == gate.GREY).all()   # grey left and right
    assert (out[5:35, 12:28] == 255).all()                           # the box itself


def test_letterbox_square_outside_the_picture_is_grey():
    img = np.full((50, 50, 3), 200, np.uint8)
    out = gate.letterbox_square(img, (-50, -50, -10, -10), pad=0.0, size=16)
    assert (out == gate.GREY).all()


def test_head_and_torso_boxes_sit_above_and_below_the_face():
    f = gate.Face((100, 100, 140, 150), 0.9, np.zeros((5, 2)))
    hb, tb = gate.head_box(f), gate.torso_box(f)
    assert hb[1] < 100 and hb[3] == 150                       # up for the hat, down to the chin
    assert tb[1] > 150 and tb[3] > tb[1] + 100               # starts under the chin
    assert tb[0] < 100 and tb[2] > 140                       # wider than the face


def test_align_face_puts_the_landmarks_on_the_template():
    cv2 = pytest.importorskip("cv2")
    frame = np.zeros((300, 300, 3), np.uint8)
    kps = gate.ARCFACE_DST * 1.5 + 50                         # the template, scaled and moved
    for x, y in kps:
        cv2.circle(frame, (int(round(x)), int(round(y))), 3, (255, 255, 255), -1)
    out = gate.align_face(frame, kps)
    assert out.shape == (112, 112, 3)
    for x, y in gate.ARCFACE_DST:
        assert out[int(round(y)), int(round(x))].max() > 100  # each landmark lands where ArcFace expects it


def test_gallery_match_save_and_load(tmp_path):
    v = np.eye(512, dtype=np.float32)[:2]
    g = gate.Gallery([gate.Person("E-1", "甲"), gate.Person("E-2", "乙", "公司")], v)
    g.save(tmp_path)
    g2 = gate.Gallery.load(tmp_path)
    assert [p.name for p in g2.people] == ["甲", "乙"]
    i, sim = g2.match(np.eye(512, dtype=np.float32)[1])
    assert (i, sim) == (1, pytest.approx(1.0))
    assert gate.Gallery().match(v[0]) == (None, -1.0)


def test_gallery_refuses_vectors_that_do_not_match_the_people(tmp_path):
    gate.Gallery([gate.Person("E-1", "甲")], np.zeros((1, 512), np.float32)).save(tmp_path)
    np.savez(tmp_path / "vectors.npz", vectors=np.zeros((2, 512), np.float32))
    with pytest.raises(ValueError):
        gate.Gallery.load(tmp_path)


def test_mean_vector_is_a_unit_vector():
    m = gate.mean_vector(np.array([[1, 0], [0, 1]], np.float32))
    assert np.linalg.norm(m) == pytest.approx(1.0) and m[0] == pytest.approx(m[1])


def _visit(judge, t0, n, person, helmet, vest, dt=0.4):
    out = None
    for i in range(n):
        d = judge.add(gate.Look(t0 + i * dt, person, 0.7 if person is not None else 0.1, helmet, vest))
        out = out or d
    return out


def test_judge_waits_then_passes_once():
    j = gate.GateJudge(settle_s=1.2, min_looks=4)
    assert j.add(gate.Look(0.0, 0, 0.7, 0.9, 0.9)) is None             # one look is not enough
    d = _visit(j, 0.4, 4, 0, 0.9, 0.9)
    assert d.kind == "pass" and d.person == 0 and d.missing == []
    assert _visit(j, 2.0, 5, 0, 0.9, 0.9) is None                     # same visit: no second decision


def test_judge_reports_missing_gear():
    d = _visit(gate.GateJudge(), 0.0, 5, 1, helmet=0.9, vest=0.2)
    assert d.kind == "gear" and d.person == 1 and d.missing == ["vest"]
    d = _visit(gate.GateJudge(), 0.0, 5, 1, helmet=0.1, vest=None)  # vest never checked counts as missing
    assert d.missing == ["helmet", "vest"]


def test_judge_unknown_when_no_registered_majority():
    d = _visit(gate.GateJudge(), 0.0, 5, None, 0.9, 0.9)
    assert d.kind == "unknown" and d.person is None
    j = gate.GateJudge(min_looks=4)
    looks = [0, None, 1, None]                                      # no majority for anyone
    out = [j.add(gate.Look(i * 0.5, p, 0.5, 0.9, 0.9)) for i, p in enumerate(looks)]
    assert out[-1].kind == "unknown"


def test_judge_new_visit_after_the_face_has_gone():
    j = gate.GateJudge(gone_s=2.0)
    assert _visit(j, 0.0, 5, 0, 0.9, 0.9).kind == "pass"
    j.no_face(5.0)                                                   # nobody for 3 s
    d = _visit(j, 5.5, 5, None, 0.9, 0.9)
    assert d is not None and d.kind == "unknown"


# -- the worker, with stand-in models (no chip, no ONNX) ------------------------------------------------------

class _Cam:
    id, name, zone = "cam13", "Hardhat", "workshop"


class _Store:
    def __init__(self):
        self.events = []

    def add(self, ev):
        self.events.append(ev)
        return True

    def save_snapshot(self, ev, img):
        assert img.ndim == 3 and img.shape[1] == 480
        return f"{ev.id}.jpg"


FACE = gate.Face((300, 100, 380, 200), 0.9, np.array([[320, 140], [360, 140], [340, 160], [325, 180], [355, 180]],
                                                    np.float32))


class _Det:
    def __init__(self, faces):
        self.faces = faces

    def detect(self, frame):
        return list(self.faces)


class _Arc:
    def __init__(self, vec):
        self.vec = vec

    def embed(self, faces):
        return np.stack([self.vec for _ in faces])


class _Clip:
    def __init__(self):
        self.calls = []

    def features(self, crops):
        self.calls.append(len(crops))
        return np.ones((len(crops), 512), np.float32)


def _probe(p_yes: bool):
    from sayguard.verify import LinearProbe
    return LinearProbe(np.zeros((2, 512), np.float32), np.array([0.0, 6.0] if p_yes else [6.0, 0.0], np.float32))


def _worker(tmp_path, registered=True, vest=True, faces=(FACE,)):
    cfg = {"gate": {"enabled": True, "camera": "cam13", "backend": "hailo", "gallery": str(tmp_path)},
           "privacy": {"blur_faces": True}}
    w = gate.GateWorker(cfg, _Store(), _Cam(), lambda p: p)
    v = np.eye(512, dtype=np.float32)[0]
    w.gallery = gate.Gallery([gate.Person("E-1", "王小明", "SayGuard", "E-1.jpg")], v[None])
    w.det, w.arc, w.clip = _Det(faces), _Arc(v if registered else np.eye(512, dtype=np.float32)[1]), _Clip()
    w.vest_probe, w.helmet_probe = _probe(vest), _probe(True)
    w._loaded = True
    return w


FRAME = np.zeros((720, 1280, 3), np.uint8)
HELMET = [((290, 40, 390, 205), "helmet", 0.8)]


def _looks(w, heads, n=5):
    out = None
    for i in range(n):
        out = out or w.look(FRAME, 1000.0 + i, heads, i * 0.4)
    return out


def test_worker_passes_a_registered_person_with_hat_and_vest(tmp_path):
    w = _worker(tmp_path)
    d = _looks(w, HELMET)
    assert d.kind == "pass"
    ev = w.store.events[-1]
    assert ev.rule_type == "gate" and ev.severity == "low" and ev.message == "通過：王小明"
    assert ev.extra["gate"]["person"]["name"] == "王小明" and ev.snapshot == f"{ev.id}.jpg"
    assert w.status()["last"]["kind"] == "pass"
    assert set(w.clip.calls) == {1}              # the detector answered for the hat: only the torso went to CLIP


def test_worker_gear_and_unknown_ring(tmp_path):
    w = _worker(tmp_path, vest=False)
    _looks(w, HELMET)
    ev = w.store.events[-1]
    assert ev.rule_id == "gate_gear" and ev.severity == "high" and "反光背心" in ev.message
    w = _worker(tmp_path, registered=False)
    _looks(w, HELMET)
    ev = w.store.events[-1]
    assert ev.rule_id == "gate_unknown" and ev.severity == "high" and ev.extra["gate"]["person"] is None


def test_worker_falls_back_to_the_hat_probe_without_a_detector_box(tmp_path):
    w = _worker(tmp_path)
    d = _looks(w, [((0, 0, 50, 50), "head", 0.9)])   # a box elsewhere: not this face
    assert d.kind == "pass" and set(w.clip.calls) == {2}


def test_worker_does_nothing_without_a_head_or_a_big_enough_face(tmp_path):
    w = _worker(tmp_path)
    assert _looks(w, []) is None and w.store.events == []
    small = gate.Face((10, 10, 40, 40), 0.9, FACE.kps)
    w = _worker(tmp_path, faces=(small,))
    assert _looks(w, HELMET) is None and w.store.events == []


def test_helmet_from_detector():
    assert gate.helmet_from_detector(FACE, HELMET) == 1.0
    assert gate.helmet_from_detector(FACE, [((295, 60, 385, 205), "head", 0.7)]) == 0.0
    assert gate.helmet_from_detector(FACE, [((0, 0, 50, 50), "helmet", 0.9)]) is None
    assert gate.helmet_from_detector(FACE, []) is None


def test_offer_copies_at_most_rate_hz(tmp_path):
    w = _worker(tmp_path)
    w.offer(FRAME, 1.0, HELMET)
    first = w._latest
    w.offer(FRAME, 1.1, HELMET)                      # at once again: dropped
    assert w._latest is first and first[0] is not FRAME


def test_hailo_run_hands_the_chip_a_buffer_it_can_write():
    """HailoRT's set_buffer refuses a read-only array, and the vest crop (letterbox_square) is np.asarray of a PIL
    image: on laptop 2 every look failed with 'array is not writeable' (12/6) until run() copied its input."""
    from types import SimpleNamespace

    class Buf:
        arr = None

        def set_buffer(self, arr):
            if not arr.flags.writeable:
                raise ValueError("array is not writeable")          # what HailoRT's binding raises
            self.arr = arr

    class Bindings:
        def __init__(self):
            self.inp, self.outs = Buf(), {}

        def input(self):
            return self.inp

        def output(self, name):
            return self.outs.setdefault(name, Buf())

    class Configured:
        def create_bindings(self):
            return Bindings()

        def run(self, bindings, timeout_ms):
            for b in bindings:
                for buf in b.outs.values():
                    buf.arr[...] = 1.0

    model = SimpleNamespace(output_names=["out"], output=lambda name: SimpleNamespace(shape=(4,)))
    net = gate.HailoNet("gate_clip", "unused.hef", (224, 224, 3))
    net._handle = SimpleNamespace(run=lambda fn: fn((model, Configured())))
    crop = gate.letterbox_square(np.zeros((100, 100, 3), np.uint8), (20, 20, 80, 80))
    assert not crop.flags.writeable                                  # the crop the door check really sends
    assert net.run(crop)["out"].tolist() == [1.0, 1.0, 1.0, 1.0]


def test_make_gate():
    cams = [_Cam()]
    assert gate.make_gate({}, _Store(), cams, lambda p: p) is None
    assert gate.make_gate({"gate": {"enabled": True, "camera": "cam99"}}, _Store(), cams, lambda p: p) is None
    g = gate.make_gate({"gate": {"enabled": True, "camera": "cam13"}}, _Store(), cams, lambda p: p)
    assert isinstance(g, gate.GateWorker) and g.status()["camera"] == "cam13"
