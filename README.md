English | [繁體中文](README.zh-TW.md)

# SayGuard

**Warehouses have cameras, but nobody can watch them all day. SayGuard lets the cameras you already own do the watching: a missing hard hat, someone in an area they should not be in, too many people in one zone — it rings within seconds.**

Plug one ASUS UGen300 (about NT$6,390) into a laptop you already have, and it watches 16 cameras at once. No new PC, no GPU server, and no video sent to the cloud.

**[Watch the 3-minute video](https://youtu.be/eridUM5wwdE)**

![SayGuard dashboard: one laptop watching 16 cameras](docs/img/stage2_dashboard_en.jpg)

<sub>The demo laptop as it ran in the finals. Fifteen warehouse feeds are NVIDIA's public synthetic warehouse videos (CC BY 4.0); the "Hardhat" feed is a live webcam.</sub>

---

## How to read this page

You don't need all of it. Find your role.

| You are | You want to know | Start with |
|---|---|---|
| Owner or plant manager | Is it for me, and what does it cost? | [Who it is for](#is-it-for-you) → [What it costs](#what-it-costs) |
| Site supervisor or safety officer | How to use it every day | [What you get](#what-you-get) → [Day to day](#day-to-day) |
| Whoever installs it | How to set it up | [Set up in three steps](#set-up-in-three-steps) |
| Judge or engineer | How the hardware and software fit | [Who does what](#who-does-what-ugen300-and-laptop) |

---

## Is it for you?

SayGuard is built for sites like this:

- **You already have cameras.** Any IP camera or recorder that outputs an RTSP stream will do — most models on the market can.
- **You need to know now.** A missing hard hat or someone walking into the stacking area has to be handled now, not found in the recording afterwards.
- **You don't want another computer just for AI.** The site has an ordinary laptop or desktop, no GPU server, and no budget for yearly cloud fees.
- **Small to mid-sized.** One UGen300 watches 16 cameras. More cameras, add another one.

Where it fits less well:

- **No cameras yet.** If you are buying cameras anyway, you would usually buy a complete system with its own server, rather than buy cameras for a UGen300.
- **You want an AI that answers questions or writes long reports all day.** The UGen300 is best at vision and slow at large language models. SayGuard uses a language model only for a moment, when you add a rule.

## What you get

### Alerts within seconds

Every camera is analysed at 10 frames per second. Someone without a hard hat for more than 2 seconds, someone entering an area with a rule on it, too many people in one zone: a red banner appears, the PC rings, and a snapshot of the event is saved.

### Add a rule by saying it

No settings screens to learn. Hold the microphone and say "warn me if more than three people are in the warehouse". SayGuard turns it into a rule card — where, how many, which hours, how many seconds before it rings, how serious — and nothing changes until you press **Enable rule**. English and Mandarin both work, and you can type instead.

<img src="docs/img/spoken_rule_card_zh.png" alt="One sentence becomes a rule card, enabled only after you confirm" width="360">

<sub>Shown in Chinese; the dashboard switches between Chinese and English.</sub>

### A second look before it rings

When someone seems to have no hard hat, SayGuard shows that person's head to the UGen300 once more and asks a single question: is there a hard hat or not? The answer goes on the alert, and alarms it rejects are not counted as violations.

### Entrance check (optional)

Point one camera at the door. SayGuard recognises registered staff and checks for a hard hat and a high-visibility vest: everything there is green; one item missing is yellow; anyone not registered is red and rings.

<img src="docs/img/entrance_check_en.png" alt="An unregistered person at the door: red card and an alarm" width="420">

### Video stays on site

Everything is analysed on your own PC and the UGen300. No internet connection is needed and no video goes to the cloud. Faces are pixelated in the camera tiles and snapshots (except on the entrance camera, which needs to recognise people). Snapshots are kept for 14 days by default, then deleted.

### Status in plain words

Readable without IT knowledge: 16/16 cameras online, UGen300 running, how much disk is left. When something is wrong it tells you what to do, for example "unplug and replug the Type-C cable".

<img src="docs/img/plain_status_zh.png" alt="System status in plain words" width="480">

<sub>Shown in Chinese.</sub>

## What it costs

| Item | Cost |
|---|---|
| ASUS UGen300 USB | About NT$6,390, paid once (CoolPC retail price, 2026-12-09) |
| Computer | Your existing Windows 11 laptop or desktop |
| Cameras and recorder | Your existing ones |
| Per camera | About NT$400 (NT$6,390 ÷ 16) |
| Power | About 2.5 W over USB |
| SayGuard software | Open source (AGPL-3.0); a commercial licence is being planned |

**Compared with buying a graphics card:** the closest in price, an RTX 3050 6GB, costs NT$8,888 and needs a desktop to go into. Without a desktop on site you also buy a CPU, motherboard, memory, SSD, power supply and case — about NT$28,500 in total (CoolPC prices, 2026-12-09). The UGen300 plugs into the laptop you already have.

## Set up in three steps

1. **Plug in the UGen300.** Use the PC's own USB-C port, not a hub.
2. **Run the installer.** One file, `SayGuard_Setup.exe`; follow the screens. It first checks the PC (Windows 11, at least 18 GB free), then installs the UGen300 driver. Download the driver from ASUS first (its licence does not let us ship it); the installer checks that it is the right file.
3. **Add your cameras.** Open the dashboard, set a PIN, then press **Add camera**: pick the brand (Hikvision, Dahua, Uniview, Hanwha, Vivotek and others have templates), enter the address and login, and you are done when the picture appears.

A rule is already on after installation: "Hard hat required on site" (except in the office zone).

The model files for the second look, speech and the language model are not in the installer (again, their licences), so they go into the models folder separately. Without them, detection and alerts still work; spoken rules fall back to a built-in simple parser. The status page says which file is missing and where it goes.

Details: [Installation](docs/INSTALL.md) · [Cameras](docs/CAMERAS.md)

## Day to day

- **At the start of the shift,** open the dashboard. The five cards at the top show how many cameras are online, how many rules are on, how many alerts were confirmed in the last 24 hours, how many false alarms the second look filtered out, and whether the language model is connected.
- **When an alert comes in,** a red banner appears and the PC rings. Open the alert card for the snapshot, the camera, the rule and the second-look result. Press **Acknowledge** when it is handled.
- **To add or change a rule,** hold the microphone and say it, or type it. Switch off or delete rules you no longer need under **Active rules**.
- **Before you leave,** open the **Daily safety report**: where things went wrong most today and what to improve. Every number in it is computed from the alert log; the language model only writes it up in plain words.
- **To keep settings from being changed,** lock them with the PIN.

## Who does what: UGen300 and laptop

We treat the UGen300 as the laptop's AI add-on: all the heavy computing goes to the UGen300, and the laptop only connects the cameras, applies the rules and shows the dashboard. It loads no AI library such as PyTorch.

| The UGen300 runs | The laptop runs |
|---|---|
| Head and hard-hat detection on 16 feeds (YOLOv8s) | Stream decoding, tracking each person |
| The second look at missing hard hats (CLIP, yes or no only) | Rules, alert log and snapshots |
| Entrance check: faces and vests (SCRFD, ArcFace, CLIP) | Face pixelation |
| Speech to text (SenseVoice, which we compiled for the chip ourselves) | The dashboard |
| Turning a sentence into a rule card (Qwen2.5-1.5B, only when you add a rule) | |

**Why does the language model run only when you add a rule?** The UGen300 computes fast, but it can only read memory so fast. Vision models are small: one set of weights sweeps the whole image again and again, so the compute stays busy. A language model reads its billion-plus parameters from memory for every word it writes, so it waits on memory. We let the UGen300 focus on vision, which is what it does best.

**Why SenseVoice for speech?** The official on-chip Whisper turns some Chinese into question marks, so we switched to SenseVoice and compiled its encoder for the UGen300 ourselves.

```mermaid
flowchart LR
  CAM["Existing cameras<br/>RTSP streams"] --> PC
  subgraph PC["Existing laptop"]
    DEC["Decode, track"] --> RUL["Rules"] --> UI["Dashboard, alerts, snapshots"]
  end
  subgraph UGEN["ASUS UGen300"]
    DET["Detect heads and hard hats"]
    CHK["Second look: hard hat or not"]
    GATE["Entrance: faces, vests"]
    STT["Speech to text"]
    LLM["Sentence → rule card"]
  end
  DEC <--> DET
  RUL <--> CHK
  RUL <--> GATE
  UI -- "hold to talk" --> STT --> LLM -- "enabled only after you confirm" --> RUL
```

More: [Hardware integration](docs/HAILO_PORT.md) · [Shared device code](sayguard/chip_session.py)

## How accurate is it?

These Stage I results were measured on a PC GPU. Measurements on the UGen300 stay on the test machine and are not published.

- **Hard-hat detection:** 0.939 mAP50 on 2,001 test images.
- **Second look:** 95.3% correct on 193 labelled head crops.
- **Spoken rules:** with synthetic voices and site noise, 90% of recordings produced exactly the right rule.

Methods and more results: [Evaluation methods and limitations](docs/results/README.md)

## Current limits

- The detector was trained on public hard-hat photos and finds heads and hard hats, so warehouse tiles box heads, not whole people.
- We have run 16 cameras on one UGen300; more cameras need another one.
- The warehouse demo videos are synthetic. Real accuracy has to be checked at the customer's site.
- Face pixelation follows the detected heads; a face that is not detected is not covered.
- The face models used for the entrance check (InsightFace weights) are for non-commercial research only. The commercial version will switch to licensed models, and the detector's commercial licence will be handled at the same time.

---

SayGuard is licensed under the [GNU AGPL-3.0](LICENSE). Hard Hats v2 and NVIDIA PhysicalAI-SmartSpaces use CC BY 4.0. The Stage I construction-site demo footage is Mixkit free clips and is not redistributed. Hailo runtime and GenAI files are obtained separately under their own terms. [Data and model licences](docs/LICENSES.md) · [Installer notices](installer/THIRD_PARTY_NOTICES.txt) · [Footage credits](docs/VIDEO_SOURCES.md)

ASUS UGen AI League · Battlefield Lightning · Workplace AI
