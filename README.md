English | [繁體中文](README.zh-TW.md)

# SayGuard

**SayGuard checks existing camera feeds for missing hard hats and unsafe proximity to vehicles. Safety officers can add rules by voice.**

ASUS UGen AI League · Battlefield Lightning · Workplace AI

**[Watch the final-round video](https://youtu.be/eridUM5wwdE)** · [Stage I PC demo](https://youtu.be/SH1x9OGXXZQ)

In Stage II, the detector, CLIP image encoder, Whisper and Qwen share one HailoRT `VDevice` in a single SayGuard process on one ASUS UGen300. [Install and verify](#install-and-verify) · [Public results](#results-from-the-stage-i-prototype)

![SayGuard dashboard](docs/img/dashboard_en.png)

<sub>Stage I hard-hat dashboard on a cloud GPU. The tile rates belong to that recording.</sub>

## The problem

Construction sites and warehouses already have cameras, but almost nobody watches them live.
A missing hard hat or a worker too close to a forklift is usually seen in the recording, after
something has happened. SayGuard lets the site change its own rules while keeping its cameras and recorder.

## What SayGuard does

- **Hard hats.** A persistent violation creates an alert and snapshot. When a head crop is available, the verifier adds its verdict. Staff can also see unchecked alerts.
- **Warehouses.** Calibrated cameras share a floor plan. SayGuard combines views of the same worker, counts people in zones and measures distances to vehicles in metres.
- **Rules and reports.** Speak or type a rule in English or Mandarin. Code checks the model's draft and the officer confirms it. On request, the daily report counts logged events and suggests actions.
- **Privacy and notifications.** Video is processed on site. The host masks face regions inferred from detections in tiles and snapshots. Browser alarms and zone-based webhooks can notify staff.

![Warehouse mode: eleven cameras on one floor plan](docs/img/warehouse_en.png)

<sub>Stage I view of synthetic Warehouse 010. The finals configuration uses Warehouse 009.</sub>

## How it fits together

One Windows host and a USB-C UGen300 serve a monitored area while the customer keeps its cameras and recorder.

```mermaid
flowchart LR
  CAM["IP cameras / NVR<br/>existing RTSP streams"]
  subgraph HOST["Host mini PC"]
    DEC["Decode and batch"]
    TRK["Tracking<br/>warehouse: floor-plan fusion in metres"]
    RUL["Rule engine<br/>persistence, zones, cooldown"]
    PRIV["Pixelate detected faces"]
    LOG[("Alert log and snapshots")]
    HEAD["Linear yes/no head"]
    CHK["Rule checker<br/>(code)"]
    REP["Report numbers<br/>(code)"]
    UI["Dashboard"]
  end
  subgraph UGEN["ASUS UGen300 · Hailo-10H"]
    DET["YOLOv8s for the active mode"]
    YN["CLIP ViT-B/32 image encoder"]
    STT["Whisper-Small"]
    LLM["Qwen2.5-1.5B via HailoRT GenAI"]
  end
  FILE["Calibrated warehouse recordings"] --> DEC
  CAM --> DEC --> DET --> TRK --> RUL
  RUL -- "hard-hat crop" --> YN --> HEAD -- "update verdict" --> LOG
  RUL --> LOG
  TRK --> PRIV --> UI
  LOG --> UI
  UI -- "spoken rule" --> STT --> LLM -- "typed rule form" --> CHK -- "officer confirms" --> RUL
  LOG --> REP --> LLM -- "picks issues and vetted fixes" --> UI
```

| Model | How the finals configurations use it |
|---|---|
| Fine-tuned YOLOv8s | One HEF per mode. Hard hats use two classes. Warehouses use six at 544×960. HailoRT decodes boxes and performs NMS on the host. |
| CLIP ViT-B/32 | The chip encodes a hard-hat crop. A 512→2 head on the host scores it. |
| Whisper-Small and Qwen2.5-1.5B-Instruct | Both run on demand. Whisper transcribes speech. Qwen drafts rules and selects report actions. |

Warehouse mode skips CLIP. Open-vocabulary YOLO-World needs PyTorch on the PC and is disabled in all three chip profiles. [Shared device code](sayguard/chip_session.py) · [Hardware integration](docs/HAILO_PORT.md)

## Why it is feasible

- **Cheap hardware.** One UGen300 (NT$6,380 retail, 2.5 W) next to the existing recorder covers a
  site area of up to 12 cameras (our coverage spec; the warehouse-mode load on the chip is measured
  in Stage II); larger sites add a box per area.
- **A port, not a rebuild.** The networks were chosen because Hailo-10H builds already exist.
  Stage II moved the detectors, the CLIP image encoder, Whisper and Qwen2.5 onto the UGen300; the
  host keeps decoding, the yes/no head and the dashboard.
- **A clear business model.** One box per site area, sold and installed through
  CCTV installers to contractors, factories and warehouses that already own cameras.

## Results from the Stage I prototype

These Stage I runs used a PC GPU, a cloud GPU for the speech test, and Hailo's emulator.

| Evaluation | Result |
|---|---|
| Hard hats, PC GPU | **0.939 mAP50** on 2,001 test images. [Detector results](docs/results/detector_metrics.json) |
| Hard-hat double-check, PC GPU | **95.3%** correct on 193 labelled head crops, with a mean of **15.2 ms per crop**. [Probe results](docs/results/probe_train.json) |
| Hard-hat spoken rules, cloud GPU | The system produced the correct rule for **90%** of recordings with synthetic voices and site noise. [Speech evaluation](docs/results/rule_parsing_spoken.json) |
| Warehouse detector, Hailo emulator | **0.9512 INT8 / 0.9475 float mAP50** on 200 validation frames at 544×960, with identical post-processing. [Matched evaluation](docs/results/site_r544_same_nms.json) |
| Forklift proximity, six synthetic test warehouses | After two alert-logic fixes, 56/61 events were covered, including repeats during cooldown. 25/61 had their own alert. The frozen run covered 54/61. [Results and protocol](docs/results/README.md#test-scenes-alerts-by-zone-kind) |

The Stage II load test drives the service with H.265 streams and spoken rules. Supply footage cleared for measurement with `--videos` and a recording with `--speech`. The device measurements stay on the test machine. [Hardware test harness](scripts/load_test.py)

## Limits

- Warehouse evaluation used synthetic footage. The detector missed most forklifts in two scenes. Worker IDs can change. Each installation needs calibrated cameras and a floor plan.
- Twelve warehouse views describe the demo layout. Capacity at another site depends on its streams and host.
- Speech tests used synthetic voices. Model loading and speech transcription can pause the camera view. Faces missed by the detector can remain visible.

## Install and verify

1. On Windows 11 x64, plug the UGen300 directly into USB-C. Run `SayGuard_Setup_<version>.exe` as administrator and select the official ASUS HailoRT 5.3.2 driver package. To build the installer, run `installer\build.ps1` on Windows with Python, pip and Inno Setup 6. [Installation](docs/INSTALL.md) · [Firmware check](docs/UGEN300.md)
2. The source checkout omits model weights and footage. For a prepared kit at `E:\sayguard`, run `E:\sayguard\provision_laptop2.ps1 -Stick E:\sayguard -Step Models` after installing. In `%ProgramData%\SayGuard\models`, use the detector and CLIP HEFs and the chip-trained `helmet_probe_hailo.npz` installed as `helmet_probe.npz`. Place the matching Whisper and Qwen HEFs in its `genai` subfolder. [Model inventory and sources](docs/DEMO_LAPTOPS.md)
3. Open `http://127.0.0.1:8000` on the host. A fresh install has no cameras. Set a PIN, test and add an RTSP camera in the wizard, then check its tile and the detector in Status. [Product config](configs/product.yaml)
4. In the English dashboard, speak “Alert me if anyone is without a hard hat for more than 5 seconds.” **LLM + checker** on the confirmation card identifies the model path. **Rule extractor** identifies the fallback. Confirm the rule. To verify alerting, choose a condition visible on the feed and inspect the resulting event and snapshot.

**Finals setup.** Laptop 1 serves recordings as RTSP cameras. Laptop 2 runs SayGuard and the UGen300. Hard-hat mode opens four network channels. Warehouse mode reads 12 synchronized recordings on laptop 2. Warehouse 009 has no forklift in view, so demonstrate a zone-entry rule there. The provisioning tool switches profiles. [Hard-hat config](configs/demo_helmet.yaml) · [Warehouse config](configs/demo_warehouse.yaml) · [Demo checklist](docs/DEMO_CHECKLIST.md)

**Source checkout.** For a standalone run, install the matching HailoRT Python wheel and `requirements-hailo.txt`. Put FFmpeg on `PATH` and the models under `SAYGUARD_WORK`. With the device free, run this command from the repository root.

```powershell
python -m sayguard serve --config configs/product.yaml
```

Without hardware, install `requirements-hailo.txt` and run `python -m pytest -q tests/test_config_demo.py tests/test_chip_session.py` to check profile wiring and device sharing with a simulated runtime.

## Further reading

[PC setup and HEF builds](docs/SETUP.md) · [Warehouse calibration and tracking](docs/SITE_MODE.md) · [Evaluation methods and limitations](docs/results/README.md)

SayGuard is licensed under the [GNU AGPL-3.0](LICENSE). Hard Hats v2 and NVIDIA PhysicalAI-SmartSpaces use CC BY 4.0. The construction-site demo footage is Mixkit free clips, not redistributed; the dashboard screenshots show frames of them under the Mixkit licence. Hailo runtime and GenAI files are obtained separately under their own terms. [Data and model licences](docs/LICENSES.md) · [Installer notices](installer/THIRD_PARTY_NOTICES.txt) · [Footage credits](docs/VIDEO_SOURCES.md)
