"""Register the people the gate lets in (12/19 demo: two of the team), and check photos against them.

Each person: a handful of photos (different angles, with and without the hard hat: its brim shades the face).
Every photo gives its largest face; the faces are aligned, turned into ArcFace vectors and averaged into the
person's one vector.  The gallery lives under @work/gate (people.json, vectors.npz, photos/<id>.jpg for the card):
never in the repository, never on GitHub.

    python scripts/gate_enroll.py add --id E-01 --name "王小明" --company "SayGuard" --photos <folder>
    python scripts/gate_enroll.py list
    python scripts/gate_enroll.py remove --id E-01
    python scripts/gate_enroll.py check --photos <folder>     # each photo against everyone registered

`check` is for choosing the threshold on photos that were not used to register (a validation set); the scored
test is the run at the door, once (never used to pick a setting).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sayguard import gate  # noqa: E402
from sayguard.config import resolve  # noqa: E402

DEFAULT_DIR = "@work/gate"
DET = "@work/models/face/scrfd_2.5g/scrfd_2.5g_bnkps.onnx"
ARC = "@work/models/face/arcface_mobilefacenet/mbf.onnx"
MIN_FACE_PX = 60
EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def imread(path: Path):
    import cv2

    data = np.fromfile(str(path), np.uint8)                 # cv2.imread cannot open non-ASCII paths on Windows
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def photos_in(folder: Path) -> list[Path]:
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in EXTS)
    if not files:
        raise SystemExit(f"no photos in {folder}")
    return files


def face_vectors(files: list[Path], det, arc) -> tuple[list[tuple[Path, np.ndarray, gate.Face]], list[str]]:
    got, notes = [], []
    for p in files:
        img = imread(p)
        if img is None:
            notes.append(f"{p.name}: cannot read")
            continue
        faces = det.detect(img)
        if not faces:
            notes.append(f"{p.name}: no face")
            continue
        f = max(faces, key=lambda fc: fc.width)
        if f.width < MIN_FACE_PX:
            notes.append(f"{p.name}: face only {f.width:.0f} px wide (need {MIN_FACE_PX})")
            continue
        vec = arc.embed([gate.align_face(img, f.kps)])[0]
        got.append((p, vec, f))
        notes.append(f"{p.name}: face {f.width:.0f} px" + (f" ({len(faces)} faces, took the largest)" if len(faces) > 1 else ""))
    return got, notes


def card_photo(img, face: gate.Face, out: Path) -> None:
    """Head and shoulders around the face, for the gate card."""
    import cv2

    x0, y0, x1, y1 = face.box
    w, h = x1 - x0, y1 - y0
    box = gate.clip_box((x0 - 0.8 * w, y0 - 0.9 * h, x1 + 0.8 * w, y1 + 0.9 * h), img.shape[1], img.shape[0])
    crop = img[box[1]:box[3], box[0]:box[2]]
    s = 480 / max(crop.shape[:2])                    # the card shows it about 100 px wide: a phone photo is too big
    if s < 1:
        crop = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    out.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise SystemExit("cannot encode the card photo")
    buf.tofile(str(out))


def load_gallery(folder: Path) -> gate.Gallery:
    return gate.Gallery.load(folder) if (folder / "people.json").is_file() else gate.Gallery()


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Register the people the gate lets in.")
    ap.add_argument("--dir", default=DEFAULT_DIR, help="gallery folder (default @work/gate)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_add = sub.add_parser("add")
    a_add.add_argument("--id", required=True)
    a_add.add_argument("--name", required=True)
    a_add.add_argument("--company", default="")
    a_add.add_argument("--note", default="", help="a line for the card, such as what they like")
    a_add.add_argument("--expires", default="", help="the pass's last valid day, YYYY-MM-DD (shown on the card)")
    a_add.add_argument("--photos", required=True, help="folder of this person's photos")
    sub.add_parser("list")
    a_rm = sub.add_parser("remove")
    a_rm.add_argument("--id", required=True)
    a_chk = sub.add_parser("check")
    a_chk.add_argument("--photos", required=True)
    a = ap.parse_args(argv)

    folder = Path(resolve(a.dir))
    g = load_gallery(folder)
    if a.cmd == "list":
        for p in g.people:
            print(p.id, p.name, p.company, p.photo)
        print(len(g.people), "registered")
        return
    if a.cmd == "remove":
        keep = [i for i, p in enumerate(g.people) if p.id != a.id]
        if len(keep) == len(g.people):
            raise SystemExit(f"nobody with id {a.id}")
        gate.Gallery([g.people[i] for i in keep], g.vectors[keep]).save(folder)
        print("removed", a.id)
        return

    det, arc = gate.ScrfdOnnx(resolve(DET)), gate.ArcfaceOnnx(resolve(ARC))
    got, notes = face_vectors(photos_in(Path(a.photos)), det, arc)
    print("\n".join(notes))
    if a.cmd == "check":
        if not g.people:
            raise SystemExit("nobody registered yet")
        for p, vec, _ in got:
            sims = g.vectors @ vec
            order = np.argsort(sims)[::-1]
            print(p.name, "  ".join(f"{g.people[i].id} {sims[i]:.2f}" for i in order))
        return

    if not got:
        raise SystemExit("no usable photo: nothing registered")
    vecs = np.stack([v for _, v, _ in got])
    mean = gate.mean_vector(vecs)
    if len(got) >= 2:
        # each photo against the mean of the others: against the mean of all, a photo of someone else still looks
        # close (it is part of that mean; two strangers give about 0.7 each)
        loo = np.array([vecs[i] @ gate.mean_vector(np.delete(vecs, i, 0)) for i in range(len(vecs))])
        print(f"{len(got)} photos; each against the others: min {loo.min():.2f}, median {np.median(loo):.2f}")
        if loo.min() < 0.35:
            worst = got[int(loo.argmin())][0].name
            print(f"warning: {worst} looks unlike the others (another person? a very dark or turned face?)")
    else:
        print("1 photo: register a few more (angles, with and without the hard hat) for a steadier match")
    best = max(got, key=lambda t: t[2].width)                     # the largest face makes the card
    photo = f"{a.id}.jpg"
    card_photo(imread(best[0]), best[2], folder / "photos" / photo)
    people = [p for p in g.people if p.id != a.id]
    vectors = [v for p, v in zip(g.people, g.vectors) if p.id != a.id]
    if a.expires:
        import datetime

        datetime.date.fromisoformat(a.expires)            # YYYY-MM-DD or a clear error before anything is saved
    people.append(gate.Person(a.id, a.name, a.company, photo, a.note, a.expires))
    vectors.append(mean)
    gate.Gallery(people, np.stack(vectors)).save(folder)
    print("registered", a.id, a.name, "->", folder)


if __name__ == "__main__":
    main()
