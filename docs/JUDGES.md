English | [繁體中文](JUDGES.zh-TW.md)

# For judges: engineering summary

SayGuard watches a warehouse's existing IP cameras from the PC the site already has. One ASUS UGen300 USB
(Hailo-10H) plugged into that PC runs every AI model: the detector that watches all cameras, the image model that
double-checks hard-hat alerts, speech recognition, the language model that turns a spoken sentence into a rule, and
the face models at the entrance. The PC decodes the streams, applies the rules and shows the dashboard.

This page lists the models, where each one runs, and what we measured on the UGen300. The raw records are in
[`docs/results/device/`](results/device/). The [README](../README.md) covers installation and daily use; the
[slides](slides/SayGuard_deck_en.pdf) and the [3-minute video](https://youtu.be/eridUM5wwdE) give the product story.

## What runs where

```mermaid
flowchart LR
  CAM["Existing IP cameras<br/>(up to 16 streams)"]
  MIC["Supervisor speaks a rule"]
  subgraph PC["Existing laptop or PC (CPU)"]
    DEC["Decode streams<br/>one frame per camera per cycle"]
    RULES["Tracking, zones, head counts,<br/>time windows, rule engine"]
    HEAD["Yes/no heads<br/>(hard hat, vest)"]
    CHECK["Rule checker"]
    UI["Dashboard, face mosaic,<br/>offline voice alerts"]
  end
  subgraph U["ASUS UGen300 USB (Hailo-10H)"]
    YOLO["YOLOv8s detector<br/>(our fine-tuned HEFs)"]
    CLIP["CLIP ViT-B/32<br/>image encoder"]
    SV["SenseVoice-Small<br/>(ported by us)"]
    QWEN["Qwen2.5-1.5B-Instruct"]
    FACE["SCRFD + ArcFace<br/>(entrance)"]
  end
  CAM --> DEC --> YOLO --> RULES --> UI
  RULES -- "possible missing hard hat" --> CLIP --> HEAD --> UI
  MIC --> SV --> QWEN --> CHECK --> RULES
  DEC -- "entrance camera" --> FACE --> UI
```

## Models

| Job | Model | Runs on | What we did |
|---|---|---|---|
| Find people, heads and vehicles in every frame | YOLOv8s in two versions: warehouse (6 classes: person, forklift, pallet truck, transporter, mobile robot, humanoid robot) and hard hat (2 classes: hard hat, bare head) | UGen300 | Fine-tuned both (warehouse: 8,000 frames from 8 NVIDIA PhysicalAI-SmartSpaces training scenes; hard hat: Roboflow Hard Hats v2), quantized to INT8 with 512 calibration images and activation clipping, compiled to HEFs with NMS inside. The finals use a 544×960 warehouse HEF that matches the cameras' 16:9 shape |
| Double-check every missing-hard-hat alert | CLIP ViT-B/32 image encoder + a 2×512 yes/no head | Encoder: UGen300. Head: PC (one small matrix multiply) | Quantized and compiled the encoder; trained the head on 2,950 crops, then retrained it on the features the chip itself produces |
| Turn speech into text (Mandarin and English) | SenseVoice-Small | Encoder: UGen300. Audio features and CTC decoding: PC | Converted and compiled it for the Hailo-10H ourselves (a 70-context HEF). It replaced the ready-made Whisper-Small HEF, which wrote some Chinese characters as "?" |
| Turn one sentence into a rule card | Qwen2.5-1.5B-Instruct (Hailo GenAI HEF) + rule checker | Model: UGen300. Checker: PC | The checker validates every field the model drafts before the supervisor sees the card; a rule goes live only when the supervisor enables it |
| Entrance: who is at the door | SCRFD-2.5G (find faces) + ArcFace MobileFaceNet (recognise) | UGen300 | Wired the Hailo Model Zoo HEFs into the same chip session; open-set matching, so a stranger is never forced onto a registered name |
| Entrance: hard hat and reflective vest | Hard-hat detector box, or CLIP + hard-hat head; CLIP + vest head | UGen300 + PC | Trained the vest head on Construction-PPE crops and retrained it on chip features |
| Everything else | — | PC | Stream decoding, tracking, zones, head counts, rule engine, face mosaic, dashboard, voice alerts |

## How the models share one UGen300

- **One process, one device.** SayGuard opens the UGen300 once (HailoRT 5.3.2) and every model attaches to that
  session ([`sayguard/chip_session.py`](../sayguard/chip_session.py)): detector, double-check, speech, language model
  and entrance models.
- **One call for all cameras.** Each cycle, one frame from every camera goes to the detector as one batch, so 16
  cameras cost one USB round trip per cycle, not sixteen. In the load test below a 16-frame batch took 132 ms.
- **The rest runs on demand.** CLIP runs only on suspected violations, speech and the language model only when someone
  adds a rule, the face models only while the detector sees a head at the entrance (at most 3 looks per second).
- **Safe model loading.** Before a large model loads (SenseVoice has 70 contexts), new chip work pauses until the chip
  is idle, then carries on.
- **Live chip view.** `/api/compute` and [`tools/ugen_monitor`](../tools/ugen_monitor/) show how busy the chip is and
  which model is using it.

### Watching the cameras, every frame

```mermaid
flowchart TD
  A["Camera frames"] --> B["PC: decode, one frame per camera"]
  B --> C["UGen300: YOLOv8s on all cameras in one batch"]
  C --> D["PC: tracking, zones, head counts, time windows"]
  D -->|"rule broken"| E{"Missing hard hat?"}
  E -->|"no: zone or head count"| H["Alert"]
  E -->|"yes"| F["UGen300: CLIP encoder on the head crop"]
  F --> G["PC: yes/no head"]
  G -->|"confirmed"| H
  G -->|"not confirmed"| I["Kept in the feed, dimmed"]
  H --> J["Snapshot with faces mosaicked, log, voice alert"]
```

### Adding a rule by voice

```mermaid
flowchart LR
  A["Hold the mic and speak"] --> B["UGen300: SenseVoice encoder"]
  B --> C["PC: CTC decoding, site vocabulary"]
  C --> D["UGen300: Qwen2.5-1.5B drafts the rule"]
  D --> E["PC: rule checker"]
  E --> F["Rule card on screen"]
  F -->|"supervisor enables"| G["Rule live on the cameras"]
```

### Entrance check

```mermaid
flowchart LR
  A["Entrance camera"] --> B["Detector sees a head"]
  B --> C["UGen300: SCRFD finds the face"]
  C --> D["UGen300: ArcFace face vector"]
  D --> E["PC: match the registered list"]
  B --> F["Hard hat: detector box or CLIP head"]
  B --> G["Vest: CLIP + vest head on the torso"]
  E --> H["About 1 s of frames pooled"]
  F --> H
  G --> H
  H --> I["Green: pass / Yellow: gear missing / Red: not registered, spoken out loud"]
```

## Measured on the UGen300

### 1. Many cameras on one UGen300 (2026-11-22)

**Setup.** Lab PC with one UGen300 USB. All models in one SayGuard process on the chip: hard-hat detector, CLIP
double-check, speech recognition (Whisper-Small at the time) and Qwen2.5-1.5B. Simulated H.265 cameras (640×360,
15 fps), each analysed at up to 10 frames per second. 60 s warm-up, then 180 s measured for each camera count; two
English rules were spoken during every run. Tool: [`scripts/load_test.py`](../scripts/load_test.py).

| Cameras | Frames analysed per camera per second (target 10) | Frames per second in total | Alert latency, median / p95 | Double-check latency, median / p95 | Alerts double-checked | SayGuard CPU, % of one core |
|---|---|---|---|---|---|---|
| 4 | 10.13 | 40.1 | 0.22 / 0.36 s | 0.33 / 0.36 s | 4 of 4 | 1.5 |
| 8 | 10.13 | 80.1 | 0.22 / 0.62 s | 0.26 / 0.62 s | 17 of 17 | 2.6 |
| 12 | 9.03 | 107.9 | 0.28 / 0.53 s | 0.34 / 0.64 s | 26 of 26 | 3.2 |
| 16 | 7.19 | 114.6 | 0.31 / 0.56 s | 0.35 / 0.71 s | 30 of 30 | 4.5 |
| 12, target 8 per camera | 8.04 | 96.0 | 0.34 / 0.52 s | 0.37 / 1.01 s | 17 of 17 | 3.4 |

Every camera got the same frame rate (cameras differ by at most 0.01 frames per second). The lab PC has 28 hardware
threads. Records: [`load_test_20261122-133728.json`](results/device/load_test_20261122-133728.json),
[`load_test_20261122-135559.json`](results/device/load_test_20261122-135559.json).

### 2. One hour on the demo laptop's USB-C (2026-12-02)

**Setup.** Demo laptop 2 (MSI GF65 Thin 10UE, on mains power) with the UGen300 plugged straight into the laptop's
USB-C port, no hub. Warehouse profile, 12 cameras (NVIDIA Warehouse_009 recordings), one hour.

- USB disconnects: **0**. The Windows device-removal events (Kernel-PnP 1010) were the same before and after the hour.
- Status read every 10 s, 345 samples: chip `ok` and detector `ok` in **all 345**.
- Qwen2.5-1.5B drafted a rule on the chip 3 times during the hour; all 3 completed.
- SayGuard's log for the hour: no chip disconnect and no chip restart.

### 3. The hard-hat double-check on the chip (2026-11-18)

- **15.5 minutes of recorded site footage**, detector and CLIP double-check both on the UGen300: 78 alerts checked,
  77 confirmed, 1 marked as a false alarm. A check took 19.2 ms on average.
- **Chip against PC, 578 validation crops:** the chip's CLIP features keep a mean cosine similarity of 0.968 to the
  PC's, and the yes/no verdicts agree on 97.2% of crops.
- **Effect on alerts** (193 held-out crops, chip INT8 arithmetic emulated in Hailo's compiler): alert precision
  rises from 51% without the double-check to 97% with it. Details in [results](results/README.md).

### 4. Speech recognition on the chip (2026-12-05)

**Setup.** Demo laptop 2, with detection on all 16 cameras running at the same time. Synthetic voices: three Mandarin
voices, and English spoken by an English voice and by two Taiwanese-accented voices. Site vocabulary correction on.
Sentences from [`hailo/sensevoice_sentences.json`](../hailo/sensevoice_sentences.json); the evaluation sentences were
never used for quantization. Before comparing, numbers become digits and punctuation is removed.

| Sentences | Clips | Character error rate | Clips fully correct |
|---|---|---|---|
| Mandarin, evaluation | 36 | 3.4% | 31 |
| English, evaluation | 24 | 1.9% | 15 |
| Mandarin, calibration | 60 | 2.0% | 48 |
| English, calibration | 30 | 1.1% | 22 |

- **0** characters written as "?" in all 210 clips (the ready-made Whisper-Small HEF produced them in Chinese).
- Median **0.26 s** per request, including the upload, while the 16-camera detection kept running.
- The finals sentences on the chip: "Alert me if anyone is at the entrance." 9 of 9 (3 voices × 3 speeds) and
  「入口有人就通知我」 3 of 3.

Record: [`sensevoice_chip_20261205.jsonl`](results/device/sensevoice_chip_20261205.jsonl). Recompute the table with
`python docs/results/device/recompute_sensevoice_cer.py`.

### 5. Entrance check, live (2026-12-06)

**Setup.** Demo laptop 2 with the live webcam at the door, two registered team members. SCRFD and ArcFace run on the
UGen300 and give the same results as their ONNX versions on the PC; the vest head was retrained on chip features.

- Green (registered, hard hat and vest), yellow (registered, gear missing) and red (not registered) were all judged
  correctly in the live test.
- About **2 s** from stepping in front of the camera to the card on screen, read out loud.

### 6. Accuracy kept through INT8 conversion

Measured with Hailo's Dataflow Compiler 5.4.0 emulator, which reproduces the chip's INT8 arithmetic
([results](results/README.md#hailo-10h-build)).

| Model | Float | INT8 for the chip |
|---|---|---|
| Hard-hat detector, mAP50 (2,001 test images) | 0.8927 | 0.889 |
| Warehouse detector 544×960, mAP50 (200 validation frames) | 0.9475 | 0.9512 |
| Warehouse detector 960×960, mAP50 (same frames) | 0.9474 | 0.9472 |
| Hard-hat double-check accuracy (193 held-out crops) | 95.3% | 95.3% |

## Where to look in the code

| What | Where |
|---|---|
| One chip session for every model | [`sayguard/chip_session.py`](../sayguard/chip_session.py) |
| Camera pipeline and detectors | [`sayguard/pipeline.py`](../sayguard/pipeline.py), [`sayguard/detectors/`](../sayguard/detectors/) |
| Hard-hat double-check | [`sayguard/verify.py`](../sayguard/verify.py), [`scripts/train_probe.py`](../scripts/train_probe.py), [`hailo/build_clip.py`](../hailo/build_clip.py) |
| SenseVoice on the chip | [`sayguard/sensevoice.py`](../sayguard/sensevoice.py), [`hailo/build_sensevoice.py`](../hailo/build_sensevoice.py) |
| Spoken rules | [`sayguard/asr.py`](../sayguard/asr.py), [`sayguard/genai.py`](../sayguard/genai.py), [`sayguard/rules/`](../sayguard/rules/) |
| Entrance check | [`sayguard/gate.py`](../sayguard/gate.py), [`scripts/build_vest_crops.py`](../scripts/build_vest_crops.py) |
| Load test | [`scripts/load_test.py`](../scripts/load_test.py) |
| Chip monitor | [`sayguard/chip_perf.py`](../sayguard/chip_perf.py), [`tools/ugen_monitor/`](../tools/ugen_monitor/) |
