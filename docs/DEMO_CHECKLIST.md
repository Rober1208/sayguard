English | [繁體中文](DEMO_CHECKLIST.zh-TW.md)

# 12/19 demo: the operations checklist (B16, #53)

This is the checklist for the live demo of the final on the two laptops. How each laptop is set up is in
[DEMO_LAPTOPS.md](DEMO_LAPTOPS.md).

The demo has one setting (captain, 12/2): `configs/demo.yaml`. There are no modes to switch.

- **Laptop 1** plays the cameras: tools/camsim sends 13 streams. Channels 1–12 are the 12 recordings of Warehouse_009, 5 minutes each, looped. Channel 13 is the hard-hat webcam (#138). Laptop 1 is only the cameras (captain, 12/2).
- **Laptop 2** runs SayGuard with the UGen300 and `configs/demo.yaml`: 16 cameras. 13 are laptop 1's streams; W10-01 … W10-03 play three recordings of Warehouse_010, another warehouse, from laptop 2's own disk.
- Every warehouse video is synthetic (NVIDIA PhysicalAI-SmartSpaces, CC BY 4.0), and the Site line at the top left of the dashboard says so. Warehouse_010 is a held-out test scene: it is played only on the two demo laptops and never used to tune anything (captain, 12/2).
- Alerts are seen on laptop 2: the red box on the tile, the alarm sound and the event list (captain, 12/2).
- One network cable joins them: laptop 1 is `192.0.2.1`, laptop 2 is `192.0.2.2`. There is no internet.
- Laptop 1 does not log in to laptop 2's dashboard (captain, 12/2). So LAN access stays off, and the network need not be Private.

The stage flow is the one the captain gives (12/5, #153). Of the stage segments planned in #153 only "one sentence lights up the warehouse" stays: taking off the hard hat, unplugging one camera and the daily report are dropped. Run the setting through first (section 6).

We assume nothing about the venue (captain, 11/12): no network, maybe too few sockets, maybe a small table. So we bring everything below.

## 1. What to bring

- [ ] Laptop 1 and its charger; laptop 2 and its charger.
- [ ] The UGen300 and its USB-C to USB-C cable. It goes into laptop 2's own USB-C port, never through a hub.
- [ ] The network cable between the laptops, and a spare. If you use a small switch, bring it and its power supply too.
- [ ] A USB-to-RJ45 adapter for a laptop without a network port, and a spare.
- [ ] The hard-hat webcam (from a1) and a USB extension cable, so that it can face where our own team member stands. A real site hard hat.
- [ ] The USB stick (C10, #52), with:
  - the installer and the ASUS driver;
  - the HEFs, with `models\genai\Qwen2.5-1.5B-Instruct.hef` and `models\genai\Whisper-Small.hef` (the language model and speech);
  - `configs\demo.yaml`;
  - `SHA256SUMS.txt`, made last.

  - `data\videos\site\Warehouse_010\Camera_0000.mp4`, `Camera_0005.mp4` and `Camera_0010.mp4`: the three Warehouse_010 cameras that laptop 2 plays from its own disk (c1 prepares them, #52; never through the shared machine).
- [ ] An extension cord and a power strip.

## 2. Set up beforehand (not on the day)

**Laptop 1**

- [ ] Set up camsim as in DEMO_LAPTOPS ("Laptop 1").
- [ ] Power, while plugged in (captain, 12/2): the screen never turns off, the laptop never sleeps, closing the lid does nothing, and the wired network adapter may not be turned off to save power.
  - Settings → System → Power & battery: screen and sleep **Never** when plugged in. Control Panel → Power Options → Choose what closing the lid does: **Do nothing** when plugged in.
  - Device Manager → Network adapters → the wired adapter → Power Management: untick "Allow the computer to turn off this device to save power".
  - Why: if laptop 1 sleeps or its network adapter is turned off, laptop 2 loses all 13 cameras.
- [ ] Put Warehouse_009's 12 recordings, `Camera_0000.mp4` … `Camera_0011.mp4` (5 minutes each), in one folder on laptop 1, for example `<SAYGUARD_WORK>\videos\site\Warehouse_009\`.
  - They are made by `python scripts/fetch_smartspaces.py train/Warehouse_009` and `python scripts/make_site_streams.py train/Warehouse_009`. Or copy the team's copy.
  - The folder must hold **these 12 videos and no other video**. With one more video, the webcam would no longer be channel 13, and camsim refuses to start. Other files, such as `streams.json`, do not matter.
  - Never Warehouse_010: it is a held-out test scene.
- [ ] The hard-hat webcam is channel 13 (#138). Plug it into a USB-A port of laptop 1, then:
  - Windows Settings → Privacy & security → Camera: turn on **Camera access** and **Let desktop apps access your camera**.
  - Find its name with camsim's FFmpeg: `<SAYGUARD_WORK>\tools\ffmpeg\bin\ffmpeg.exe -hide_banner -list_devices true -f dshow -i dummy`.
    - The name is in quotes on the line that ends in `(video)`. The error about `dummy` at the end is normal.
    - If the name has Chinese characters, use the `Alternative name` printed under it instead, and always plug the webcam into that same USB port.
    - If two `(video)` lines show the same name, disable laptop 1's built-in camera (Device Manager → Cameras → Disable device). Otherwise camsim may open the built-in one.
- [ ] Copy `tools\camsim\camsim.env.cmd.example` to `tools\camsim\camsim.env.cmd`, then set two things in the copy:
  - the webcam's name: `set "CAMSIM_WEBCAM=<the name>"`;
  - the arguments: `set "CAMSIM_ARGS=--channels 13 --codec h264 --names W09-01,W09-02,W09-03,W09-04,W09-05,W09-06,W09-07,W09-08,W09-09,W09-10,W09-11,W09-12,Hardhat --input <the folder> --input webcam"`.

  These are the names and order of `configs/demo.yaml`: channel N is the Nth video in name order, and the webcam comes last. If the shortcut opens no window, check two things first: the folder holds exactly the 12 videos, and the `CAMSIM_WEBCAM` line is set.
- [ ] Double-click the shortcut: **13 / 13** tiles show LIVE, and cam13 Hardhat shows the webcam's picture.

**Laptop 2**

- [ ] Check the stick first, in any PowerShell (`E:\sayguard` stands for the folder on the stick that holds the files): `powershell -NoProfile -ExecutionPolicy Bypass -File E:\sayguard\provision_laptop2.ps1 -Stick E:\sayguard -Step Verify`. Every file must be `OK`.
  - It fails when the installer, the ASUS driver `.zip` or one of the three product models is missing.
  - **These pass even when they are missing**, with a `WARN  missing ...` line each, so read the warnings: the two `models\genai\` files, `configs\demo.yaml` and the three Warehouse_010 recordings.
- [ ] Install SayGuard, plug the UGen300 in and update its firmware, as DEMO_LAPTOPS says ("Laptop 2"; in Chinese, LAPTOP_TEST sections 3 and 4). **The models and the demo setting can only go in after the installer**: it makes `%ProgramData%\SayGuard`.
- [ ] After the installer, with the cable plugged in and laptop 1 switched on (the `Network` step needs a wired link): open an **administrator** PowerShell, go into the folder on the stick (for example `Set-Location E:\sayguard`) and paste this whole block.
  - It stops at the first step that fails, and the last line says `ALL DONE` or `STOPPED`. Fix the cause and paste it again: every step can run twice.
  ```powershell
  $stick = (Get-Location).Path
  $pv = Join-Path $stick 'provision_laptop2.ps1'
  powershell -NoProfile -ExecutionPolicy Bypass -File $pv -Stick $stick -Step Models
  if ($LASTEXITCODE -eq 0) { robocopy (Join-Path $stick 'data') "$env:ProgramData\SayGuard" /E /NFL /NDL; if ($LASTEXITCODE -lt 8) { $global:LASTEXITCODE = 0 } }
  if ($LASTEXITCODE -eq 0) { powershell -NoProfile -ExecutionPolicy Bypass -File $pv -Stick $stick -Step 'Power,Updates,Network' }
  if ($LASTEXITCODE -eq 0) { powershell -NoProfile -ExecutionPolicy Bypass -File $pv -Stick $stick -Step Mode -Mode demo }
  if ($LASTEXITCODE -eq 0) { 'ALL DONE' } else { 'STOPPED: fix the error above, then paste the block again' }
  ```
  In order, it does:
  - the models, the language model and speech included;
  - the stick's `data\` into `%ProgramData%\SayGuard`, copied by this administrator PowerShell so that the next install keeps the folder (do not drag files there in Explorer): the three Warehouse_010 recordings land in `%ProgramData%\SayGuard\videos\site\Warehouse_010\`;
  - power and Windows Update;
  - the fixed address;
  - the demo setting: the service then runs `configs/demo.yaml`, also after a cold boot. `-Mode product` goes back to the product settings.
- [ ] Set the PIN on laptop 2's own screen. The demo keeps its records, PIN, cameras and rules in `%ProgramData%\SayGuard\state-demo\`. Leave **LAN access** off.
- [ ] Keep laptop 2 lean (captain, 12/2): only SayGuard, the ASUS driver, the demo's models and `configs\demo.yaml`. After `-Mode demo`, `-Step Clean -DryRun` lists what the old modes left behind, and the same without `-DryRun` deletes it (DEMO_LAPTOPS, "Laptop 2").
- [ ] Keep **10 GB or more** free on laptop 2's data disk. Below that the status light turns yellow.
- [ ] To change versions, **run the new installer directly. Do not uninstall first**: uninstalling deletes the cameras and the rules by default.
- [ ] After every cold boot, and after the cable has been out and in: on laptop 2, `Test-NetConnection 192.0.2.1 -Port 8554` must say `True`. If it says False, plug both ends of the cable in again and try again.

## 3. On the day, before the show

1. [ ] Plug in the power strip and both chargers; connect the cable. Plug the webcam into laptop 1 and point it where our own team member will stand, never at the audience.
2. [ ] Laptop 1: switch it on and start camsim (the desktop shortcut) **once**. After about a minute all 13 tiles show LIVE, cam13 Hardhat with the webcam's picture.
   - Minimizing or covering the camsim window, or the screen turning off, no longer stops the streams (#46).
   - **Never press the desktop shortcut again while camsim is open**: it opens a second window, and when one of the two is closed while the other is hidden, all 13 streams stop within 6 s. A minimized window comes back from the taskbar. If there are two, first make sure the original is on the screen with its thumbnails moving, then close the extra one.
3. [ ] Laptop 2 starts in three steps, and no more (captain, 12/2): plug in the UGen300 first, switch it on, and once the service is up (**3–4 minutes** after a cold boot) open the dashboard. Switch it on early. **Do not reboot shortly before the demo.**
4. [ ] On laptop 2, the screen shows the dashboard only (captain, 12/2):
   - **Edge**, not Chrome, with one tab only, `http://127.0.0.1:8000`, full screen (F11), logged in with the PIN. With 16 tiles the dashboard uses most of the browser's connections to SayGuard; in Chrome on laptop 2 the last tiles had no picture and the alarm got no new events (#138);
   - no yellow bar at the top saying "The alarm cannot see new events". If it is there, close every other tab and browser window, then reload the page;
   - every other program closed;
   - Windows Do not disturb on, and Norton in silent mode, so that no notification pops up during the demo.
5. [ ] **Click once on the page** ("Click to enable the alarm sound"). Until someone clicks, a browser stays silent.
6. [ ] Switch the dashboard to **EN** (the demo is in English). Speech follows the dashboard's language.
7. [ ] **Warm up after every SayGuard restart**: on laptop 2, speak one throwaway rule and press Cancel. This loads the speech and language models onto the chip, and the first load makes everything pause for a moment.
8. [ ] The Status light is green, and **exactly** the 16 cameras W09-01 … W09-12, Hardhat and W10-01 … W10-03 are listed and online.
   - A camera or rule added in a rehearsal stays saved: delete it before the show.
   - Open the Hardhat camera: under "Rules on this camera", only "Hard hat required on site" is listed. Delete any other rule listed there: a rule left from a rehearsal, said without a place, covers every camera.
9. [ ] Just before going on stage, look at both laptops (captain, 12/2):
   - laptop 1: camsim shows **13 / 13 LIVE**. If not, close camsim with X and start it once from the shortcut;
   - laptop 2: all 16 tiles show a picture, and every old alert in the event list is acknowledged. Each time camsim stops, laptop 2 gets 13 "camera offline" alerts, every one high and ringing; left there, the alarm keeps ringing and a new alert does not stand out.
10. [ ] Project laptop 2 only.

## 4. During the show

The parts below go by topic.

**Alerts on laptop 2**

- An alert shows on laptop 2 only: a red box on the tile, the alarm sound, and a row in the event list. Laptop 1 runs camsim and nothing else.
- A hard-hat alert is marked confirmed once the double-check agrees. The dashboard marks a rejected check **False alarm filtered**.
- The alarm keeps sounding until someone at laptop 2 presses **Acknowledge** (captain, 12/3; no code change). Press it once and the beeping stops. The presenter can say: "The system keeps reminding us until someone confirms it has been handled." The captain decides at the rehearsal who presses it.

**The hard-hat webcam** (#138)

- The webcam shows that SayGuard takes a live stream from a real camera (captain, 12/5, #153). Taking off the hard hat is not on stage, and the detection's accuracy is not shown on this camera: it is told with the warehouse results.
- The hard-hat rule stays on this camera: anyone in view without a hard hat for more than 2 s raises a hard-hat alert, marked confirmed once the double-check has decided (up to about 30 s). Press **Acknowledge** on laptop 2 to stop the sound.
- If the webcam comes loose: after about 10 s laptop 2 shows Hardhat offline. Plug it back in: the tile comes back by itself. If it has not come back after a minute, press Unplug and then Reconnect on cam13 in laptop 1's camsim window.

**Pulling the cable** (#53 acceptance 3; not on stage)

This setting has no local copy of the footage. While the cable is out, laptop 1's 13 cameras are offline; W10-01 … W10-03 keep playing from laptop 2's disk.

1. Pull the cable between the laptops. After about 10 s laptop 2 shows the cameras offline and sounds the alarm. Acknowledge it.
2. Wait **at least 15 s**, then plug the cable back in. Each camera goes back to its live stream by itself, usually within about 10 s, and is recorded online again.
3. Laptop 1's Unplug / Reconnect buttons show the same for one camera: that tile goes offline while the others keep working.

## 5. Never

- Never show a chip number: no frame rate, latency, load or power. `configs/demo.yaml` hides them on the dashboard, the tiles and the status page. Do not open `/api/state` or `/api/events` on the projector either, and do not say any. Stage I's Model Zoo estimates are not shown or said either (lead, #53).
- Never project raw JSON (`/api/events`, `/api/state`).
- Never name a camera `A`, `Day` or `Night`: such a name is taken for a shift and refused.
- Never reboot or uninstall during the event.
- Never point the webcam at the audience. It films our own team member only.
- Never open the Camera app or a video-call app on laptop 1 while camsim runs: it takes the webcam away from camsim.
- Never press camsim's desktop shortcut while camsim is open.

## 6. What only the two laptops can check

**Run it through first** (captain, 12/2)

With the UGen300 on laptop 2. b1 and c1 do this together.

1. [ ] On laptop 1, plug in the webcam and the network cable, then double-click the desktop shortcut: **13 / 13** LIVE.
2. [ ] c1 switches laptop 2 to `configs/demo.yaml` by pasting the block of section 2 ("Laptop 2", #52): it also copies the three Warehouse_010 recordings from the stick and ends with `-Step Mode -Mode demo`. Plug the UGen300 into laptop 2 before switching it on, then switch it on and wait for the service. Open `http://127.0.0.1:8000` in laptop 2's own browser. The PIN is set on laptop 2 only.
3. [ ] All 16 tiles show a picture: 13 from laptop 1, where camsim shows 1 receiver on every channel, and W10-01 … W10-03 from laptop 2's own files. The 15 warehouse tiles box hard hats and heads only, never whole people or robots: this is expected. The Site line at the top must show the whole text (`Synthetic warehouse videos: NVIDIA, CC BY 4.0 · Hardhat: live webcam`) clear of "SayGuard": take one screenshot with the English and one with the Chinese interface. If it does not fit, post them on #53; do not shorten it yourself.
4. [ ] The Hardhat tile shows the webcam's picture live and stays online while the 15 warehouse tiles run. This is all the webcam has to show (captain, 12/5).
5. [ ] Post a screenshot of the 16 tiles on #138. Write down honestly whether the picture or the alerts slow down with 16 cameras.

If a tile stays black: on laptop 2, run `Test-NetConnection 192.0.2.1 -Port 8554`. If it says False, plug both ends of the cable in again and try again. If it still says False, post the result on #138. If only W10-01 … W10-03 are black, look that `%ProgramData%\SayGuard\videos\site\Warehouse_010\` holds `Camera_0000.mp4`, `Camera_0005.mp4` and `Camera_0010.mp4`; if not, paste the block of section 2 again.

**Then**

Run on laptop 2 (c1's laptop), with laptop 1, and recorded:

- #138, as the captain decided on 12/5 (#153): the webcam streams into laptop 2 steadily, with the 15 warehouse cameras;
- #53 acceptance 3: the cable pulled and plugged back (section 4).

The three examples (#53 acceptance 2) and the backup recordings for the stage wait until lead says what the captain's stage flow (12/5) needs. Date every recording.

## 7. After the final

- [ ] Delete the alert snapshots of the rehearsals and of 12/19 on laptop 2 (they show our team members). In an **administrator** PowerShell, delete those days' folders (named like `20261219`) in `%ProgramData%\SayGuard\state-demo\snapshots\`. Delete only folders inside `snapshots`: `state-demo` also holds the PIN, the cameras and the rules. Snapshots are otherwise kept 14 days.
