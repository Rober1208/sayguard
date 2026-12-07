English | [繁體中文](VIDEO_SOURCES.zh-TW.md)

# Demo video sources

On stage, laptop 1 streams the eight hard-hat clips (`cam01` through `cam08`) from the
[A15 footage package](#demo-footage-package-demo-laptop-1). `scripts/convert_footage.py` builds them
from [`configs/demo_footage.yaml`](../configs/demo_footage.yaml). In warehouse mode, laptop 2 plays
synchronized, calibrated camera recordings from its own disk. Both sets of videos are stored outside this repository.

## Ten Mixkit clips for the hard-hat fallback

If you need to make your own streams, use the ten [Mixkit](https://mixkit.co/) clips below
([laptop setup guide](LAPTOP_TEST.zh-TW.md), section 2, step 6). The [Mixkit Stock Video Free License](https://mixkit.co/license/#videoFree)
allows their use without attribution. For each camera, `scripts/make_streams.py` starts at the listed offset
and produces a silent 60 s clip at 960 px wide and 10 fps, looping shorter clips as needed.

| Camera | Name | Mixkit clip | Save as | Start (s) | License |
|---|---|---|---|---|---|
| cam01 | Site Gate | [Man on the phone near a construction site](https://mixkit.co/free-stock-video/man-on-the-phone-near-a-construction-site-1442/) | `mixkit-1442.mp4` | 0 | Mixkit Stock Video Free License |
| cam02 | Site Office | [Young people working together in the office](https://mixkit.co/free-stock-video/young-people-working-together-in-the-office-42641/) | `mixkit-42641.mp4` | 0 | Mixkit Stock Video Free License |
| cam03 | Excavation Pit | [Excavation crane lifts a rock into a truck](https://mixkit.co/free-stock-video/excavation-crane-lifts-a-rock-into-a-truck-4069/) | `mixkit-4069.mp4` | 0 | Mixkit Stock Video Free License |
| cam04 | Scaffold | [Two construction workers](https://mixkit.co/free-stock-video/two-construction-workers-1436/) | `mixkit-1436.mp4` | 0 | Mixkit Stock Video Free License |
| cam05 | House Frame | [Construction workers at a house under construction](https://mixkit.co/free-stock-video/construction-workers-at-a-house-under-construction-1459/) | `mixkit-1459.mp4` | 0 | Mixkit Stock Video Free License |
| cam06 | Welding Bay | [Welder working at a construction](https://mixkit.co/free-stock-video/welder-working-at-a-construction-4125/) | `mixkit-4125.mp4` | 0 | Mixkit Stock Video Free License |
| cam07 | Warehouse Aisle | [Young worker doing inventory](https://mixkit.co/free-stock-video/young-worker-doing-inventory-4705/) | `mixkit-4705.mp4` | 0 | Mixkit Stock Video Free License |
| cam08 | Loading Dock | [Courier worker preparing boxes on a loading truck](https://mixkit.co/free-stock-video/courier-worker-preparing-boxes-on-a-loading-truck-31346/) | `mixkit-31346.mp4` | 0 | Mixkit Stock Video Free License |
| cam09 | Maintenance Shop | [Mechanic pouring oil into an engine](https://mixkit.co/free-stock-video/mechanic-pouring-oil-into-an-engine-41937/) | `mixkit-41937.mp4` | 0 | Mixkit Stock Video Free License |
| cam10 | Site Walk | [Architect talking to businessmen](https://mixkit.co/free-stock-video/architect-talking-to-businessmen-4648/) | `mixkit-4648.mp4` | 0 | Mixkit Stock Video Free License |

### Getting the clips

The licence prohibits redistributing the source clips, and Mixkit forbids automated bulk downloads.
To rebuild A15, download the eight sources in `configs/demo_footage.yaml` by hand, then follow the
[package instructions](#demo-footage-package-demo-laptop-1). Use the steps below for the ten-clip fallback.

1. `python scripts/fetch_videos.py list` prints the pages above, the name to save each clip under and the raw folder (`<work dir>/videos/raw`; the work dir is `D:/ugen-work` unless `SAYGUARD_WORK` says otherwise).
2. Open each page in a browser, click Download and save the video in the raw folder under the name in "Save as", e.g. `mixkit-1442.mp4`. Any resolution works for the fallback.
3. `python scripts/fetch_videos.py check` reports missing or broken files. If the browser kept Mixkit's own file name (or the file under the expected name turns out to be a saved web page), leave the downloaded video in the raw folder or point `--inbox` at the download folder and add `--rename`: a file whose name contains the clip id is given the expected name (copied when it comes from `--inbox`). Once all ten are present, `check` writes `raw/manifest.json` and, unless one already exists, `videos/selection.json` with the camera assignment above (`--force` replaces it).
4. `python scripts/make_streams.py` turns them into `videos/streams/cam01.mp4` … `cam10.mp4`.

By default, the older `scripts/score_clips.py` runs trained detectors on sampled frames to rank clips.
It writes the scores to `videos/clip_scores.json` and camera assignments to `videos/selection.json`.
Both footage workflows use fixed camera lists without running the scorer. A15 reads its list from YAML,
and `fetch_videos.py check` supplies the ten-clip fallback preset. SayGuard trains its hard-hat detector
on Hard Hats v2 and uses Mixkit footage only for display. The Mixkit licence prohibits using the clips
to train or improve AI.

## Warehouse mode: NVIDIA PhysicalAI-SmartSpaces scenes

Warehouse mode uses **NVIDIA PhysicalAI-SmartSpaces, MTMC_Tracking_2026**: synthetic
warehouses filmed by time-synchronized, calibrated 1080p 30 fps cameras with overlapping views,
with floor plans and ground truth, licensed **CC BY 4.0**
([dataset card](https://huggingface.co/datasets/nvidia/PhysicalAI-SmartSpaces)). Credit:
"NVIDIA PhysicalAI-SmartSpaces (MTMC_Tracking_2026), CC BY 4.0"; changes: every 3rd frame kept
(10 fps), scaled to 1280 px, SayGuard overlays and face pixelation added. In the stage demo
([`configs/demo.yaml`](../configs/demo.yaml)), laptop 1 streams the 12 cameras of `train/Warehouse_009`, and laptop 2
plays cameras 0, 5 and 10 of `train/Warehouse_010` from its own disk. `train/Warehouse_010` is a held-out test
scene: it is played only on the two demo laptops and never used to tune any parameter (the captain, 12/2).
All SmartSpaces scenes used, including those used to train the detector, are listed in
[LICENSES.md](LICENSES.md#nvidia-physicalai-smartspaces-scenes-used).

### Scenes made into streams

| Scene | Role | Cameras | Stream frames (10 fps) | Config |
|---|---|---|---|---|
| `train/Warehouse_010` | held-out test | 11 | 3000 | `configs/warehouse.yaml` |
| `train/Warehouse_013` | test | 10 | 3000 | `configs/eval/warehouse_013.yaml` |
| `train/Warehouse_015` | test | 10 | 3000 | `configs/eval/warehouse_015.yaml` |
| `train/Warehouse_018` | test | 3 | 3000 | `configs/eval/warehouse_018.yaml` |
| `train/Warehouse_019` | test | 3 | 3000 | `configs/eval/warehouse_019.yaml` |
| `val/Warehouse_022` | test | 4 | 3090 | `configs/eval/warehouse_022.yaml` |
| `train/Warehouse_012` | validation | 8 | 3000 | `configs/eval/warehouse_012.yaml` |
| `val/Warehouse_020` | validation: the site-mode settings were chosen here; 16 cameras, outside the 12-camera spec | 16 | 3000 | `configs/eval/warehouse_020.yaml` |
| `train/Warehouse_009` | stage demo and development (twin of training scene W008) | 12 | 3000 | `configs/demo_warehouse.yaml` (demo), `configs/eval/warehouse_009.yaml` (development) |
| `train/Warehouse_017` | development only (twin of test scene W018) | 3 | 3000 | `configs/eval/warehouse_017.yaml` |

The detector never trained on a test scene, the settings were chosen on the validation scenes, and the test buildings differ from the training ones.
The team viewed W010 while developing the tracker, and W018 shares its room with development scene W017.
These two tests are therefore non-blind.
The detector-training scenes are not turned into streams: `scripts/prepare_site_dataset.py`
samples frames straight from the downloaded videos.

### Making the streams

Both scripts take the scene by its dataset path and write under the work directory
(`D:/ugen-work` unless `SAYGUARD_WORK` says otherwise). Downloading needs `huggingface_hub`;
converting needs `ffmpeg` and `ffprobe` on PATH.

```bash
python scripts/fetch_smartspaces.py train/Warehouse_009     # calibration, floor plan, ground truth, all videos
python scripts/make_site_streams.py train/Warehouse_009     # frame-locked 10 fps streams
```

1. `fetch_smartspaces.py` puts `calibration.json`, `map.png`, `ground_truth.json` and
   `videos/Camera_XXXX.mp4` into `@work/datasets/smartspaces/<split>/<scene>/`. Depth maps are
   skipped; downloads resume and retry. `--no-videos` fetches only calibration, ground truth and
   map, `--no-gt` skips the ground truth, `--cameras 0 1 2` fetches only those cameras.
2. `make_site_streams.py` writes `@work/videos/site/<scene>/Camera_XXXX.mp4` (1280×720, 10 fps,
   H.264, no audio) and `streams.json`. Options: `--cameras`, `--step` (default 3: 30 → 10 fps),
   `--width` (default 1280), `--jobs` (parallel ffmpeg processes, default 4), `--threads`
   (per process), `--force` (re-encode outputs that already verify).

How `make_site_streams.py` makes the streams, and why:

- **Frame lock.** Site mode fuses every camera on one floor plan, and the ground truth is indexed
  by source frame, so output frame k must be source frame 3k in every camera. Frames are picked
  by index (`select` on the frame number, timestamps rewritten afterwards), not with `fps=`,
  which picks by timestamp and can slip by one frame. A trailing partial group is dropped so
  every camera ends on the same frame.
- **Checks.** A source that is still being copied (size changing) or was cut short (fewer
  packets than the container index lists) is skipped. Each encode must show that the decoder
  delivered every source frame with no decode errors (ffmpeg 6.1 or newer reports this; with an
  older ffmpeg the script warns that alignment is unchecked), and the output must have exactly
  ⌊source frames / step⌋ frames at source fps / step and the requested width. Output goes to a
  `.part.mp4` first, so an interrupted run never leaves a finished-looking stream.
- **Constant rate.** File sources are paced by the frame rate OpenCV reports, so every stream is
  encoded at an exact constant rate; cameras whose average rates differ are reported, because one
  of them would play faster and drift out of the lock.
- **`streams.json`** records the scene, source fps, step, fps, frame size, frame count (the
  shortest camera) and camera list. `scripts/eval_site.py` reads step and fps from it to line
  every stream frame up with its ground-truth frame.
- Re-runs verify existing outputs and skip them; a stream whose source is no longer on disk is
  kept only if the last `streams.json` lists it for the same settings.

In the live demo the server plays the files frame-locked (`SyncedFileGroup` in
`sayguard/sources.py`): one reader takes frame k of every file and publishes them together, and
all files rewind together at the end of the shortest one.

An evaluation scene is prepared with the same two commands and its own path, e.g.
`python scripts/fetch_smartspaces.py val/Warehouse_022` and
`python scripts/make_site_streams.py val/Warehouse_022`. Each `configs/eval/warehouse_0XX.yaml`
repeats its commands in its header; the evaluation itself is described in
[SITE_MODE.md](SITE_MODE.md).

## Demo footage package (demo laptop 1)

On the stage, demo laptop 1 plays its eight cameras from recordings (hard-hat mode,
[DEMO_CHECKLIST.md](DEMO_CHECKLIST.md)). The package is described by
[`configs/demo_footage.yaml`](../configs/demo_footage.yaml): one entry per camera with its source
page, licence and credit line. Warehouse mode is not part of it: laptop 2 plays Warehouse_009 from
its own disk ([`configs/demo_warehouse.yaml`](../configs/demo_warehouse.yaml)). The footage is not in
this repository; the converted files are kept in the team's cloud storage and the lead is given the
path privately.

| Step | Command | What it does |
|---|---|---|
| 1 | `python scripts/convert_footage.py --list` | lists the clips, their formats and whether their source files are on this PC |
| 2 | `python scripts/footage_check.py <video or folder>` | one contact sheet per video (a frame every 10 s, time stamped) and the loop-seam ratio |
| 3 | `python scripts/convert_footage.py` | writes `<work dir>/footage/demo/720p_h264/cam01.mp4` ... `cam08.mp4`, the H.265 copies `720p_h265/cam07.mp4` and `cam08.mp4`, and `convert_manifest.json` (which encoder made each file) |
| 4 | copy `720p_h264/cam01.mp4` ... `cam08.mp4` into `<work dir>/videos/streams/` on laptop 1, and on laptop 2 for the local copies | laptop 1 gives channel N the Nth file of that folder in name order. They replace the files `make_streams.py` writes there (same clips, same order): do not run it again afterwards |

How the files are made: the end of the cut is crossfaded into its start (`loop.crossfade_s`), so a
player that starts over does not jump; a cut shorter than `loop.min_loop_s` is repeated until it is
that long; the frame rate is constant, there is a key frame every 2 s with closed GOPs and no
B-frames, and there is no sound. Encoding uses the graphics card (NVENC) where it works and
libx264 / libx265 otherwise (`--encoder auto|nvenc|cpu`). The config's `caption` ("Simulated scene: Mixkit stock
footage, actors") is burned into the top right corner of every file. `formats` in the config is what every clip
is made in (720p H.264); a clip's `extra_formats` adds to it, and `--formats` replaces both.

| Rule | Why |
|---|---|
| Every clip lists its source page, licence, licence text and credit line | The lead audits them before a clip is used; the credits below repeat them |
| No retained test scene (W010, W013, W015, W018, W019, W022) is in the package; a clip of one would have to say `use: demo-laptops-only` | They may be shown on the two demo laptops only, never on the shared chip machine, and nothing may be tuned on them: warehouse mode shows Warehouse_009 instead (lead, #53) |
| Mixkit clips are only shown: nothing is calibrated, tuned or measured on them | The Mixkit licence forbids using them to train or improve AI (lead's audit of 11/14, #44) |
| Hard-hat clips are downloaded by hand into `<work dir>/videos/raw` (see "Getting the clips" above) | Mixkit forbids scripted downloads |
| Every clip carries the caption "Simulated scene: Mixkit stock footage, actors" | The Mixkit licence forbids a false or misleading depiction of the people in the clips: they are actors, and the demo raises "no hard hat" alerts on them (lead's audit of 11/14, #44) |
| Faces are shown as they are: no face check, no blurring | The captain's decision of 11/14 (#44) |

### Credits for the demo footage

Hard-hat mode, eight stock clips, one per camera of laptop 1. Licence: Mixkit Stock Video Free License
(<https://mixkit.co/license/#videoFree>). Credit line:

> Not required by the licence. Credit shown anyway: Video by Mixkit (https://mixkit.co), Mixkit Stock Video Free License

| Clip | Camera | Source |
|---|---|---|
| cam01 | Gate | <https://mixkit.co/free-stock-video/man-on-the-phone-near-a-construction-site-1442/> |
| cam02 | Office | <https://mixkit.co/free-stock-video/young-people-working-together-in-the-office-42641/> |
| cam03 | Excavation | <https://mixkit.co/free-stock-video/excavation-crane-lifts-a-rock-into-a-truck-4069/> |
| cam04 | Scaffold | <https://mixkit.co/free-stock-video/two-construction-workers-1436/> |
| cam05 | Framing | <https://mixkit.co/free-stock-video/construction-workers-at-a-house-under-construction-1459/> |
| cam06 | Welding | <https://mixkit.co/free-stock-video/welder-working-at-a-construction-4125/> |
| cam07 | Aisle | <https://mixkit.co/free-stock-video/young-worker-doing-inventory-4705/> |
| cam08 | Dock | <https://mixkit.co/free-stock-video/courier-worker-preparing-boxes-on-a-loading-truck-31346/> |

The licences above were copied from this page and from [LICENSES.md](LICENSES.md); the lead
audited the Mixkit licence on 11/14.
