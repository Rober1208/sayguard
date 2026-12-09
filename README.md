English | [繁體中文](README.zh-TW.md)

# SayGuard

**SayGuard uses a warehouse's existing cameras to spot missing hard hats, people entering restricted areas and zones over their headcount limit, and raises an alert within seconds.**

No new computer and no GPU server: plug one ASUS UGen300 (about NT$6,390) into the laptop you already have, and it analyses 16 cameras at once. The video never leaves the site.

**[Watch the 3-minute video](https://youtu.be/eridUM5wwdE)** · **[Final slides (PDF)](docs/slides/SayGuard_deck_en.pdf)** ([Chinese version](docs/slides/SayGuard_deck_zh-TW.pdf))

![SayGuard dashboard: one laptop watching 16 cameras](docs/img/stage2_dashboard_en.jpg)

<sub>The demo laptop as it ran in the finals. Fifteen warehouse feeds are NVIDIA's public synthetic warehouse videos (CC BY 4.0); the "Hardhat" feed is a live webcam.</sub>

---

## How to read this page

You don't need all of it. Find your role.

| You are | You want to know | Start with |
|---|---|---|
| Owner or plant manager | Is it for me, and what does it cost? | [Who it is for](#is-it-for-you) → [What it costs](#what-it-costs) |
| Site supervisor or safety officer | How to use it every day | [What you get](#what-you-get) → [The dashboard](#the-dashboard-block-by-block) → [Day to day](#day-to-day) |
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

## The dashboard, block by block

![The seven blocks of the dashboard](docs/img/stage2_dashboard_guide_en.jpg)

1. **Header toolbar:** the system and site name on the left; on the right, in order:
   - **Setup Wizard:** the PIN, cameras, safety mode, rules and alarm sound. You set them here the first time and can run it again later.
   - **Status Check:** the system's state in plain words, and what to do when something is wrong.
   - **Integrations:** send alerts to your own systems (webhooks), choosing which zones each output receives.
   - **Sound Alert:** turns the PC's alarm sound on or off.
   - **PIN Lock:** locks the settings with the PIN; changing rules or cameras needs a login.
   - **EN / 中文:** switches the interface language. The clock is on the far right.
2. **Summary cards:**
   - **Cameras online:** how many cameras have a picture, for example 16/16.
   - **Active rules:** how many rules are on, out of how many.
   - **Alerts confirmed · 24 h:** alerts in the last 24 hours; the small line shows how many were raised in total.
   - **False alarms filtered by double-check:** alarms the second look rejected in the last 24 hours; the small line shows how many still wait for it.
   - **Local LLM:** whether the language model is connected. When it is not, spoken rules use the built-in rule extractor.
3. **Live cameras:** one tile per camera, analysed at 10 frames per second. Under each tile: the camera name, its zone, how many people are in view now, and how many of them have no hard hat (red when anyone does). Click a tile to enlarge it and see the rules on that camera and its recent alerts. **Manage** edits or removes cameras; **Add camera** adds one.
4. **Say a rule:** hold the yellow microphone and say a rule (English or Mandarin), or type it and press **Check**. Click a line under **Try an example** and it is turned into a rule card straight away. "SenseVoice → LLM → checker" names the three steps a sentence goes through: speech to text, the language model writing a rule card, and code checking it. Nothing changes until you press **Enable rule** on the card.
5. **Active rules:** one card per rule, with its name, severity (high, medium, low), where and when it applies and how many seconds before it rings. The switch pauses or resumes it; the bin deletes it. **Sensitivity** has three settings:
   - **Low:** waits twice as long and counts only the detections the model is surer of, for fewer false alarms.
   - **Medium:** the rule as written.
   - **High:** waits half as long, for faster alerts.
6. **Live alerts:** newest first. Each card has the event snapshot (faces pixelated), the severity, what happened, the camera and zone, the time and the second-look result:
   - **Confirmed by double-check:** the UGen300 looked again and confirmed the missing hard hat.
   - **False alarm filtered:** the second look judged it a false alarm; it is not counted as a violation.
   - **Not checked:** only hard-hat alerts get the second look; alerts from other rules show this.

   Click a card for the large picture and all the details.
7. **Status bar:** whether the detector, open-vocabulary detection, alert double-check and speech (ASR) are each running, and which model each uses; a green dot means all is well. **Daily safety report** on the right builds today's report in one click.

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
