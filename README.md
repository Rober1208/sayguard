English | [繁體中文](README.zh-TW.md)

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/sayguard_logo_light.svg">
    <img src="docs/img/sayguard_logo_dark.svg" alt="SayGuard logo" height="56" align="absmiddle">
  </picture>
  SayGuard
</h1>

**SayGuard is a real-time, lightweight workplace-safety system that works with the ASUS UGen300 USB. A quick-to-deploy solution built for small and mid-sized warehouses.**

**[Watch the 3-minute video](https://youtu.be/eridUM5wwdE)** · **[Final slides (PDF)](docs/slides/SayGuard_deck_en.pdf)** ([Chinese version](docs/slides/SayGuard_deck_zh-TW.pdf))

**[For judges: engineering summary](docs/JUDGES.md)**: the models, what runs on the UGen300, and what we measured on the chip.

![SayGuard dashboard: one laptop watching 16 cameras](docs/img/stage2_dashboard_en.jpg)


---
## Set up in three steps

1. **Plug in the UGen300.** Use the PC's own USB-C port, not a hub.
2. **Run the installer.** One file, `SayGuard_Setup.exe`; follow the screens. It first checks the PC (Windows 11, at least 18 GB free), then installs the UGen300 driver. Download the driver from ASUS first (its licence does not let us ship it); the installer checks that it is the right file.
3. **Add your cameras.** Open the dashboard, set a PIN, then press **Add camera**: pick the brand (Hikvision, Dahua, Uniview, Hanwha, VIVOTEK and others have templates), enter the address and login, and you are done when the picture appears.

A rule is already on after installation: "Hard hat required on site" (except in the office zone).

The model files for the second look, speech and the language model are not in the installer (again, their licences), so they go into the models folder separately. Without them, detection and alerts still work; spoken rules fall back to a built-in simple parser. The status page says which file is missing and where it goes.

Details: [Installation](docs/INSTALL.md) · [Cameras](docs/CAMERAS.md)

## How to use it

### Get to know the dashboard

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

### Day to day

- **At the start of the shift,** open the dashboard. The five cards at the top show how many cameras are online, how many rules are on, how many alerts were confirmed in the last 24 hours, how many false alarms the second look filtered out, and whether the language model is connected.
- **When an alert comes in,** a red banner appears and the PC rings. Open the alert card for the snapshot, the camera, the rule and the second-look result. Press **Acknowledge** when it is handled.
- **To add or change a rule,** hold the microphone and say it, or type it. Switch off or delete rules you no longer need under **Active rules**.
- **Before you leave,** open the **Daily safety report**: where things went wrong most today and what to improve. Every number in it is computed from the alert log; the language model only writes it up in plain words.
- **To keep settings from being changed,** lock them with the PIN.


SayGuard is licensed under the [GNU AGPL-3.0](LICENSE). Hard Hats v2 and NVIDIA PhysicalAI-SmartSpaces use CC BY 4.0. The Stage I construction-site demo footage is Mixkit free clips and is not redistributed. Hailo runtime and GenAI files are obtained separately under their own terms. [Data and model licences](docs/LICENSES.md) · [Installer notices](installer/THIRD_PARTY_NOTICES.txt) · [Footage credits](docs/VIDEO_SOURCES.md)

ASUS UGen AI League · Battlefield Lightning · Workplace AI
