English | [繁體中文](LICENSES.zh-TW.md)

# Third-party data, models and code

The competition rules require entrants to hold the rights to every image, video, model
and dataset they use. Everything below is used under its published license; nothing
restricted is redistributed in this repository.

SayGuard itself: Copyright (C) 2026 逼寶隊, released under the GNU AGPL-3.0 ([LICENSE](../LICENSE)).

## Data

| Item | Source | License | Use |
|---|---|---|---|
| Hard Hats v2 (19,745 images, classes `hardhat` / `no-hardhat`) | Roboflow Universe "hard-hats-fhbh5", mirrored as `keremberke/hard-hat-detection` on Hugging Face | CC BY 4.0 (attribution) | Training/validation/test of the hard-hat detector (classes renamed `helmet` / `head` by `scripts/prepare_dataset.py`); crops for the alert yes/no check; calibration images for the Hailo INT8 builds (never the test split) |
| Demo camera footage, hard-hat mode | Mixkit (see `docs/VIDEO_SOURCES.md`) | Mixkit Stock Video Free License | Simulated CCTV streams; clips are **not** committed: they are downloaded by hand from the listed pages (`scripts/fetch_videos.py list` / `check`) |
| Ultralytics Construction-PPE (1,000 images, 12 classes, among them `vest` / `no_vest`) | [docs.ultralytics.com/datasets/detect/construction-ppe](https://docs.ultralytics.com/datasets/detect/construction-ppe) | CC BY 4.0 (attribution) | Door check: torso crops from the `vest` / `no_vest` boxes (`scripts/build_vest_crops.py`) train the reflective-vest probe on CLIP image features (`scripts/train_probe.py`). Not committed |
| Door check gallery: photos and face vectors of the registered team members | Taken by the team, with the members' consent | Not shared | Kept in `@work/gate` on the demo laptop; never committed |
| NVIDIA PhysicalAI-SmartSpaces, MTMC_Tracking_2026 (synthetic warehouses: synchronized calibrated videos, calibration, floor plans, 2D/3D ground truth) | [huggingface.co/datasets/nvidia/PhysicalAI-SmartSpaces](https://huggingface.co/datasets/nvidia/PhysicalAI-SmartSpaces) | CC BY 4.0 (attribution) | Warehouse mode: demo footage, evaluation, and training data for the site detector; every scene used and its role are listed below. Not committed; `scripts/fetch_smartspaces.py` downloads single scenes |

Faces are pixelated locally, on site (today the PC prototype; the UGen300 in Stage II), in every
dashboard tile and saved snapshot (`sayguard/privacy.py`): from each detected head in hard-hat mode,
and from the top of each detected person box in warehouse mode (taller for a box cut off at the
bottom or a crouching worker). A face the detector misses is not pixelated; how often that
happens is not measured.

### Hard Hats v2

Credit: "Hard Hats v2, Roboflow Universe (https://universe.roboflow.com/roboflow-universe-projects/hard-hats-fhbh5),
CC BY 4.0", used through its Hugging Face mirror https://huggingface.co/datasets/keremberke/hard-hat-detection.
Changes: classes renamed `helmet` / `head` and labels converted from COCO to YOLO format
(`scripts/prepare_dataset.py`).

### Ultralytics Construction-PPE

Credit: "Ultralytics Construction-PPE Dataset, Ultralytics team, November 2026, CC BY 4.0" (https://docs.ultralytics.com/datasets/detect/construction-ppe). Changes made: only the `vest` and `no_vest` boxes are used; each is grown a little, cut out, centred on a grey square and resized to 224 x 224. The images are not redistributed.

### NVIDIA PhysicalAI-SmartSpaces: scenes used

Credit: "NVIDIA PhysicalAI-SmartSpaces (MTMC_Tracking_2026), CC BY 4.0". Scenes are named by
their dataset path: `train/` and `val/` are NVIDIA's folders, not SayGuard's roles. SayGuard's
own role for each scene is in the second column (the evaluation protocol is in
[SITE_MODE.md](SITE_MODE.md), the numbers in [FACTS.md](FACTS.md)).

| Scene | SayGuard role | What was used |
|---|---|---|
| `train/Warehouse_010` | **Test** scene (`configs/warehouse.yaml`). It is played only on the two demo laptops (three of its cameras in `configs/demo.yaml`) and never used to tune any parameter (the captain, 12/2). Not a blind test: the tracker was developed while watching it, and its zones came from the old demo config | 11 camera videos, calibration, floor plan; ground truth only to score |
| `train/Warehouse_013`, `train/Warehouse_015`, `train/Warehouse_018`, `train/Warehouse_019`, `val/Warehouse_022` | **Test**: the detector was never trained on them and the measured settings were not chosen on them; floor plans distinct from the training scenes. W018 is the twin of development scene W017, which was used to develop the alert logic | camera videos, calibration, floor plan; ground truth only to score |
| `train/Warehouse_012` | **Validation** | camera videos, calibration, floor plan; ground truth only to score |
| `val/Warehouse_020` | **Validation**: the measured site-mode settings (worker confidence filter, vehicle confidence, forklift distance pad, 40 px "in view" height) were chosen on this scene only. Same building as training scenes W000-W007, 16 cameras (outside the 12-camera spec) | camera videos, calibration, floor plan; ground truth only to score |
| `train/Warehouse_009`, `train/Warehouse_017` | **Development**; W009 is also the stage demo's warehouse scene (`configs/demo_warehouse.yaml`). W009 is the twin of training scene W008 (same building, same cameras), W017 the twin of test scene W018 | camera videos, calibration, floor plan; ground truth only to score |
| `train/Warehouse_000`, `_002`, `_004`, `_006`, `_008`, `_011`, `_014`, `_016` | **Site detector training**: 8,000 images from 8 scenes in 5 buildings (W000, 002, 004 and 006 are one building; W016: cameras 0-8 for training, its other cameras for the training-time validation split); never used for evaluation | frames sampled from the camera videos, labels from the ground-truth visible 2D boxes (`scripts/prepare_site_dataset.py`) |
| `train/Warehouse_001`, `_003`, `_005`, `_007`, `val/Warehouse_021` | Not used for training or evaluation | calibration, floor plan and ground truth only; no video |

Changes made (CC BY 4.0 asks for them to be indicated):

- Demo and evaluation streams: every 3rd source frame kept (30 → 10 fps), scaled to 1280 px
  wide, re-encoded as H.264 without audio (`scripts/make_site_streams.py`); in the dashboard,
  SayGuard overlays and face pixelation are added.
- Detector training: sampled frames saved as JPEG at 1280 px wide, with YOLO labels converted
  from the ground truth (`scripts/prepare_site_dataset.py`).
- The ground truth never enters the live pipeline; `scripts/eval_site.py` uses it only to score.

## Models

| Model | License |
|---|---|
| YOLOv8s (COCO pre-trained) and our fine-tuned weights (hard-hat detector, 2 classes; warehouse site detector, 6 classes), YOLO-World v2-S weights | AGPL-3.0 (Ultralytics) |
| CLIP ViT-B/32: text encoder (YOLO-World class embeddings) and image encoder (alert yes/no check); Hailo Model Zoo `clip_vit_b_32_image_encoder` for Hailo-10H | MIT (OpenAI) |
| Whisper-Small | MIT (OpenAI) |
| SCRFD-2.5G (face detection) and ArcFace MobileFaceNet (face recognition) for the door check: Hailo Model Zoo `scrfd_2.5g` and `arcface_mobilefacenet`, built for Hailo-10H (v5.5.0) | Hailo Model Zoo: MIT. The weights come from InsightFace, whose pretrained models are for **non-commercial research purposes only** |
| SenseVoice-Small (FunAudioLLM, Tongyi Lab, Alibaba Group); ONNX export by k2-fsa sherpa-onnx (Apache-2.0); our files `SenseVoiceSmall_encoder.hef` and `SenseVoiceSmall_host.npz` are built from it by `hailo/build_sensevoice.py` | FunASR Model Open Source License 1.1: use, copy, modify and share; attribute the source and authors and keep the model's name |
| Qwen2.5-1.5B-Instruct | Apache-2.0 (Alibaba Qwen) |
| Qwen2-VL-2B-Instruct (optional VLM check) | Apache-2.0 (Alibaba Qwen) |

Our fine-tuned weights are not in this repository (they live in `@work/models/`). The site
detector weights are trained on SmartSpaces frames, so anyone sharing them should carry the
CC BY 4.0 credit line above. The door check's reflective-vest probe (`vest_probe*.npz`) is trained on
Construction-PPE crops, so it carries that dataset's CC BY 4.0 credit line too.

## Code dependencies

Ultralytics (AGPL-3.0), FastAPI/Starlette (MIT), Uvicorn (BSD-3),
OpenCV (Apache-2.0), PyTorch (BSD-3), Transformers (Apache-2.0), Ollama (MIT),
opencc-python-reimplemented (Apache-2.0), huggingface_hub (Apache-2.0, `scripts/fetch_smartspaces.py`),
motmetrics (MIT, `scripts/eval_site.py`), pycocotools (BSD-2-Clause, `hailo/eval_int8.py`),
NumPy (BSD-3), PyYAML (MIT), Pydantic (MIT), HTTPX (BSD-3), psutil (BSD-3), Accelerate (Apache-2.0),
Pillow (MIT-CMU), python-multipart (Apache-2.0), ftfy (Apache-2.0), regex (Apache-2.0), the Ultralytics
CLIP fork (MIT), pytest (MIT), onnxruntime (MIT, `hailo/eval_same_nms.py`), edge-tts (LGPL-3.0, only
`scripts/eval_spoken_rules.py`), Hailo Model Zoo (MIT); Hailo Dataflow Compiler and HailoRT (Hailo license, downloaded from the
Hailo Developer Zone, not redistributed here). FFmpeg (LGPL or GPL depending on the build) is
run as a separate program by the stream and dataset scripts; the installer carries an LGPL build
of it (see the installer section below).
mediamtx (MIT) is the RTSP server of the fake-camera bench (`scripts/fake_cameras.py` and
`scripts/check_codecs.py`, see `docs/CAMERAS.md`); it is downloaded separately and not
redistributed.

Because the detector code path uses Ultralytics (AGPL-3.0), this repository is released
under the AGPL-3.0 as well (see `LICENSE`), which keeps the combination compliant. Note that the
competition's IP clause (winners grant ASUS/Intel/Hailo a licence to the entry) does not
change third-party licences.


## Stage II installer: what it carries

The installer (`installer/`, built by `installer/build.ps1`) shows the AGPL-3.0 text on its first
page and installs `LICENSE` and `THIRD_PARTY_NOTICES.txt` into the program folder. The notices
file is written by hand; it is the list that ships, and `build.ps1` stops if a Python package in
the bundled Python is not named in it. This table is the summary; the full list of Python
packages with their licences is section 2 of `installer/THIRD_PARTY_NOTICES.txt`.

| Component | Licence | In the installer |
|---|---|---|
| SayGuard (逼寶隊) | GNU AGPL-3.0 | Yes, as source code in the bundled Python's path (`sayguard\`, `web\`) |
| Python 3.12.10 (embeddable) | PSF-2.0 | Yes, unmodified apart from `python312._pth`; its `LICENSE.txt` is in `python\` |
| 27 Python packages (FastAPI, Starlette, Uvicorn, OpenCV headless, NumPy, Pillow, Pydantic, HTTPX, ... and what they pull in) | MIT, BSD-3-Clause, Apache-2.0, PSF-2.0, MIT-CMU; certifi is MPL-2.0 | Yes; each keeps its own `dist-info` licence files |
| OpenCV's bundled FFmpeg DLL (`cv2\opencv_videoio_ffmpeg510_64.dll`) | LGPL-2.1 (text in the wheel's `LICENSE-3RD-PARTY.txt`) | Yes, a separate DLL |
| `ffmpeg.exe`: BtbN "lgpl" build, FFmpeg n8.1.3, commit 8dca1586f4 | LGPL-3.0 (no GPL components) | Yes, unmodified, run only as a separate program; build, licence text and source in `ffmpeg\SOURCE.txt` and `ffmpeg\LICENSE.txt`. The LGPL grants rights to the code; it does not settle patents on H.264 or H.265, and we make no statement about them |
| WinSW 2.12.0 (`sayguard-service.exe`) | MIT | Yes |
| Our Hailo model files (`helmet_yolov8s.hef`, `helmet_probe.npz`) | AGPL-3.0 (derived from Ultralytics YOLOv8s weights, which Ultralytics holds are covered by the AGPL-3.0; the probe works on CLIP features, MIT) | Only if they were in the folder the installer was built from; not in git |
| Inno Setup 6 (builds the setup program) | Inno Setup License (free for any use, redistribution of the setup programs allowed) | The compiler is not shipped; the setup program contains its runtime |
| HailoRT 5.3.2, the UGen300 driver, hailo-ollama | Hailo licence: the EULA that comes inside HailoRT's install folder (`copyright\hailo_firmware_eula`); the `hailort` wheel carries no licence text of its own | No. The owner downloads ASUS's package; the installer's driver step (C7, #51) is to check it and run it |
| Hailo GenAI HEFs (the chip builds of the language and speech models) | Hailo licence | No. The owner gets them from Hailo's official source and puts them in SayGuard's data folder (the demo laptop copies them from the team's USB stick); while one is missing, the status page names it |
| Qwen2.5-1.5B-Instruct | Apache-2.0 (Alibaba Qwen); the attribution is in the notices file | No |
| Whisper, CLIP ViT-B/32 | MIT (OpenAI) | No |
| SenseVoice-Small and our files built from it | FunASR Model Open Source License 1.1; the attribution is in the notices file | No; copied to SayGuard's data folder like the GenAI HEFs |
| YOLO-World v2-S weights, Ultralytics | AGPL-3.0 | No |
| mediamtx | MIT | No; the camera simulator on the development and demo PCs |

The `hailort` wheel carries no licence text; the text that comes with the package is Hailo's EULA, so HailoRT is listed under "Hailo licence" and not under an open-source licence.
