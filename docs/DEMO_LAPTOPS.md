English

# The two demo laptops

For the 12/19 final the demo runs on two laptops joined by one network cable. Laptop 1 plays the cameras
and shows what it is sending; laptop 2 runs SayGuard with the UGen300. This page has both: laptop 1 first, laptop 2 after it (C10, #52).

## Laptop 1: the cameras and the streaming screen

Laptop 1 sends 13 camera streams (12 Warehouse_009 recordings and the webcam) to laptop 2 and shows them, so the judges see at a glance that the pictures
SayGuard works on are really streams from another PC. It runs B2's `scripts/fake_cameras.py` (mediamtx plus
one FFmpeg per camera, docs/CAMERAS.md) and the screen on top of it, `tools/camsim/camsim.py` (C16, #46).
Nothing here goes into the SayGuard installer.

### What the screen shows

- **Top:** how many streams are going out (`13 / 13`), the total bandwidth (of the sub-streams, which SayGuard reads), and whether laptop 2 is connected
  (waiting, connected, or disconnected with the seconds since it went away).
- **Every camera:** its picture, its name, a red LIVE dot, the codec (H.264 or H.265), the frames sent, the bit
  rate (kbit/s) and how many receivers read it. All of it updates once a second.
- **Unplug / Reconnect** on every camera: stops or starts that one stream, so SayGuard on laptop 2 records
  the offline alert and then connects again by itself.
- **The clock.** The pictures carry B2's burned-in clock; laptop 2's screen shows the same clock, so the audience
  can compare the two and see it is live.
- **Only the streaming side.** The screen shows no number about the chip (frame rate, latency, power): measured
  chip numbers stay out of anything shown to others.
- **Language.** The screen opens in Chinese; the button at the top switches to English (`?lang=en` in the address
  does the same).

### Set it up (once)

1. **Windows 11, Python 3.12 on the `PATH` (so `pythonw.exe` is found), and this repository** (clone it, or copy the folder). Then
   `pip install opencv-python-headless pyyaml` (`opencv-python-headless` is for the pictures: without it the tiles stay black;
   `pyyaml` is needed to start at all, because `scripts/fake_cameras.py` reads the SayGuard settings).
   **Set the work folder:** `setx SAYGUARD_WORK C:\sayguard-work` (any folder on a drive this laptop has), then open a new terminal or
   sign out and in. Without it the default is `D:/ugen-work`, and most laptops have no D: drive.
2. **The tools**, as docs/CAMERAS.md section 1 says: `mediamtx.exe` in `<SAYGUARD_WORK>\tools\mediamtx\` and an FFmpeg
   with libx264 and libx265 in `<SAYGUARD_WORK>\tools\ffmpeg\bin\`. They stay on this laptop only: they are not part of
   the installer, and the licence list (C11, #57) names them as demo-laptop tools.
3. **The pictures:** the recordings in `<SAYGUARD_WORK>\videos\streams\` (where `scripts/make_streams.py` puts them; the folder or the
   files you list with `--input` in the next step). Use the demo footage; test scenes kept for evaluation must not be used here.
4. **Settings:** copy `tools\camsim\camsim.env.cmd.example` to `tools\camsim\camsim.env.cmd` and edit the line
   `set "CAMSIM_ARGS=..."` (number of cameras, names, `--input`, codec). The file stays on this laptop.
5. **The network:** one cable between the two laptops (or a small switch), fixed addresses, no Wi-Fi.
   Give laptop 1 `192.0.2.1/24` and laptop 2 `192.0.2.2/24` (no gateway) on the wired adapters. Windows treats a
   new wired network as Public: either set it to Private, or add a firewall rule that also covers Public. As an
   administrator:
   `netsh advfirewall firewall add rule name="SayGuard demo cameras" dir=in action=allow protocol=TCP localport=8554 profile=any`
   and, for UDP, `... protocol=UDP localport=8000-8001 profile=any`.
   On first launch, allow mediamtx through Windows Firewall. The prompt may enable only the current network profile.
   If you previously declined the prompt, change the mediamtx inbound Block rules to Allow in `wf.msc` first.
   Run this in an administrator PowerShell on laptop 1 so the allow rules cover both Private and Public.
   ```powershell
   Get-NetFirewallApplicationFilter | Where-Object { $_.Program -match '\\mediamtx\.exe$' } | Get-NetFirewallRule | Set-NetFirewallRule -Profile Private, Public
   ```
6. **The shortcut:** right-click `tools\camsim\start_camsim.cmd`, Send to, Desktop (create shortcut). It starts
   `pythonw.exe` (no black console window).

### Run the demo

1. Double-click the shortcut. After about a minute the window opens with 13 tiles; every one shows LIVE.
2. On laptop 2, SayGuard adds two of the cameras (Add camera, brand Hikvision, laptop 1's address `192.0.2.1`,
   **port 8554** (the fake cameras use 8554; SayGuard's default is 554), channels 1 and 2, no login, or the user and password you set with `--user` and `--password`).
   The top of the screen on laptop 1 changes to "Laptop 2: connected" and those tiles show a receiver.
3. **Unplug demo:** press Unplug on a camera that laptop 2 uses. After about 10 s SayGuard on laptop 2 shows the
   offline alert. Press Reconnect: the picture comes back by itself and SayGuard records the camera as online again.
4. **Stop:** close the window, or press Stop all. Everything ends within a few seconds: mediamtx and all the FFmpeg
   processes are gone from Task Manager (nothing keeps running in the background). A window that is only minimized,
   covered, or on a screen that has switched off keeps everything running, however long: the page may stop reporting
   after a while, and that no longer stops anything (it used to, after 180 s of silence). If Edge was killed and left
   the background programs behind, run `python scripts\fake_cameras.py --shutdown`.

### If something is wrong

| Sign | Look at |
|---|---|
| The window does not open, or a tile stays dark | Run `python tools\camsim\camsim.py` in a terminal: it prints what failed. A missing `mediamtx.exe` or FFmpeg is said by name. |
| A tile shows OFFLINE or STARTING for long | The camera's FFmpeg is retrying (`python scripts\fake_cameras.py --status` shows `last_error`). |
| Laptop 2 cannot connect | Check the wired addresses and cable, then check that the mediamtx inbound rules allow both Private and Public (setup step 5). |
| Port 9980 or 9990 is in use | An earlier run is still alive: `python scripts\fake_cameras.py --shutdown`, or end `python.exe` in Task Manager. |

## Laptop 2: SayGuard with the UGen300

Laptop 2 is the PC the judges look at: it runs SayGuard, installed with the real installer (C5, C7), shows 16 cameras (13 streams
from laptop 1 and 3 Warehouse_010 recordings played from its own disk) and does the chip work on the UGen300. Nothing is changed by hand in the program: it is installed, then set up with
`tools/demo/provision_laptop2.ps1`. The installer records are the material for C13 (#59); record the install.

### The machine

- The Windows 11 laptop chosen for the demo (D3). The UGen300 goes into a **USB-C port of the laptop itself, with a USB-C to USB-C
  cable, never through a hub** (ASUS requires it; the installer only reminds, it cannot check it). A port that gives 3 A is better.
  A USB-C dock counts as a hub: on 12/2 the UGen300 behind one showed up in Device Manager only as "Unknown USB Device (Port Reset Failed)",
  and in the laptop's own USB-C port it came up at once.
- 16 GB of RAM or more; a wired network port (built in, or a USB-A to RJ45 adapter, because the USB-C port is the chip's).
- On mains power all the time. At least 18 GB free on C: (the installer checks it; the alert pictures of the 14 days kept count too,
  so look again before the last install, after two weeks of rehearsal).

### The USB stick (kept by the team, taken to the venue; nothing of it is in git)

One folder, for example `sayguard\`:

| File | From |
|---|---|
| `SayGuard_Setup_<version>.exe` | `installer\build.ps1` |
| the ASUS driver `.zip` | the ASUS UGen300 support page (the installer's driver page asks for it) |
| `models\helmet_yolov8s.hef` | the detector, built by the team |
| `models\clip_vit_b_32.hef` | **A4's rebuild only**, SHA-256 `4ea51e507d5eea76308280b36c4fe5a79508a8f73f7e18dc8a9d06e189a455ec` (`docs/results/clip_hef_int8.json`). An older file with the same name has the same input shape and would be loaded without a word: the script refuses any other file under this name |
| `models\helmet_probe.npz` | the 2 x 512 head retrained on chip features for A12. Copy `helmet_probe_hailo.npz` to the stick as `helmet_probe.npz` |
| `models\genai\*` | use the two HailoRT 5.3 files from `work\models\genai`. Keep the names `Qwen2.5-1.5B-Instruct.hef` and `Whisper-Small.hef` |
| `provision_laptop2.ps1` | this script itself, so the stick can set up laptop 2 without the repository (copy it from `tools\demo\`) |
| `configs\demo.yaml` | the one demo configuration (#53): 16 cameras, 13 streamed from laptop 1 and 3 local recordings. Copied from the repository's `configs\` folder; the Mode step uses it |
| `data\videos\site\Warehouse_010\` | `Camera_0000.mp4`, `Camera_0005.mp4` and `Camera_0010.mp4`, the three cameras laptop 2 plays from its own disk. Warehouse_010 is a held-out test scene: it is played on the demo laptops only and never used to tune anything. Download and convert it on your own PC (`python scripts/fetch_smartspaces.py train/Warehouse_010 --cameras 0 5 10 --no-gt`: the demo needs no ground truth, then `python scripts/make_site_streams.py train/Warehouse_010 --cameras 0 5 10`); once the copies on the stick match their SHA-256, delete the downloaded and the converted files from that PC (#52) |
| `SHA256SUMS.txt` | made on the PC that downloaded the files: one line per file, `<sha256>  <path inside the folder>` |

The folder under `data\` matches the layout of `%ProgramData%\SayGuard`, so it is copied there with the same relative path (step 4 below).
Laptop 2 needs no other recordings: the other 13 pictures come from laptop 1 over the cable.
`-Step Verify` checks every file it finds in the stick folder except `SHA256SUMS.txt`. An unlisted file or a hash mismatch fails verification.
Verification can still pass if a demo file (the two `models\genai\` files, `configs\demo.yaml` or one of the three Warehouse_010 recordings) is missing; it prints a `WARN  missing ...` line for each one that is not there. Check them against the table before making the manifest.

Make `SHA256SUMS.txt` in PowerShell, inside the folder:

```powershell
$root = (Get-Location).Path
Get-ChildItem -Recurse -File | Where-Object Name -ne 'SHA256SUMS.txt' | ForEach-Object {
  '{0}  {1}' -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower(), $_.FullName.Substring($root.Length + 1) } |
  Set-Content SHA256SUMS.txt -Encoding ascii
```

### Set it up

Everything is done in an administrator PowerShell, with the stick plugged in (`E:\sayguard` below):

1. **Check the stick first, anywhere:** `powershell -NoProfile -ExecutionPolicy Bypass -File provision_laptop2.ps1 -Stick E:\sayguard -Step Verify`.
   Any bad hash or missing required file fails verification. Missing demo-only files give warnings. Check that the summary reports zero missing demo files before rehearsal.
2. **The laptop:** `... -Stick E:\sayguard` (the default steps Power, Updates, Network, Verify):
   - *Power:* on mains power never sleep, never turn the screen off, closing the lid does nothing.
   - *Updates:* Windows Update paused for 35 days (the most Settings allows). Look in Settings > Windows Update: it says "paused until". Pause it
     again before the rehearsals that come later.
   - *Network:* the wired adapter gets the fixed address `192.0.2.2/24`, no gateway (laptop 1 is `192.0.2.1`), and the network is
     marked **Private**: the SayGuard firewall rule opens TCP 8000 for the local subnet on Private and Domain networks only. Use `-Ip`,
     `-Adapter` if the defaults do not fit. Laptop 1 and laptop 2 are joined by one cable (or a small switch); nothing uses the venue's Wi-Fi or the internet.
3. **Install SayGuard** (record the screen): run `SayGuard_Setup_<version>.exe` from the stick. On the driver page choose the ASUS `.zip`
   from the stick; Windows asks whether to trust Hailo: tick "Always trust" and press Install (the page before it says so).
4. **Put the models in:** `... -Stick E:\sayguard -Step Models`. It checks each file's SHA-256 against the stick's list (and the CLIP
   encoder against the pinned one) before copying any of them into `%ProgramData%\SayGuard\models`, then stops the SayGuard service while it copies and starts it again.
   A missing detector HEF prevents detection. A missing CLIP encoder or probe leaves hard-hat alerts unchecked.
   The same step copies the files present in `models\genai\`. Check for both `Whisper-Small.hef` and
   `Qwen2.5-1.5B-Instruct.hef`. If Whisper is missing, type the rule. If Qwen is missing, the rule extractor can parse the text.
   **Demo configuration (C10, #52):** `... -Stick E:\sayguard -Step Mode -Mode demo` (or `product`) makes the service run that
   configuration. There is only one demo configuration, `configs\demo.yaml`: 13 streams from laptop 1 and the 3 local Warehouse_010 recordings, hard-hat detection, the review, the
   language model and speech all on the chip. The step checks it on the stick against `SHA256SUMS.txt`, copies it into `C:\Program Files\SayGuard\configs`,
   changes the `--config` in `sayguard-service.xml` (the first XML is kept as `sayguard-service.xml.orig`), restarts the service and waits until it
   answers. If it does not answer within 300 s (`-ModeSeconds`) the old config is put back and the step fails. The XML stays on disk, so the setting is the
   same after a cold boot; running the SayGuard installer again puts `product.yaml` back, and `-Mode product` does the same by hand. Without `-Mode` the step
   only says which configuration the service runs. The old `helmet` and `warehouse` modes are gone (12/2).
   After installation, switch on laptop 1, connect the cable and open an administrator PowerShell in the stick folder on laptop 2.
   To run `Models`, copy the stick's `data\` into `%ProgramData%\SayGuard` (the three Warehouse_010 recordings), apply `Power,Updates,Network` and finish with `-Step Mode -Mode demo` in one pass,
   paste this block. It stops at the first step that fails and its last line says `ALL DONE` or `STOPPED`; fix the cause and paste it again, since every step can run twice.

   ```powershell
   $stick = (Get-Location).Path
   $pv = Join-Path $stick 'provision_laptop2.ps1'
   powershell -NoProfile -ExecutionPolicy Bypass -File $pv -Stick $stick -Step Models
   if ($LASTEXITCODE -eq 0) { robocopy (Join-Path $stick 'data') "$env:ProgramData\SayGuard" /E /NFL /NDL; if ($LASTEXITCODE -lt 8) { $global:LASTEXITCODE = 0 } }
   if ($LASTEXITCODE -eq 0) { powershell -NoProfile -ExecutionPolicy Bypass -File $pv -Stick $stick -Step 'Power,Updates,Network' }
   if ($LASTEXITCODE -eq 0) { powershell -NoProfile -ExecutionPolicy Bypass -File $pv -Stick $stick -Step Mode -Mode demo }
   if ($LASTEXITCODE -eq 0) { 'ALL DONE' } else { 'STOPPED: fix the error above, then paste the block again' }
   ```

   Copy `data\` from that administrator PowerShell (the block uses `robocopy`), never by dragging it in Explorer: a file in `%ProgramData%\SayGuard`
   that is not owned by the administrators makes the next install move the whole folder aside.
   **Keep laptop 2 lean (12/2):** the judges look at laptop 2, so it holds only what the demo uses: SayGuard, the ASUS driver, the models
   (hard-hat detector, CLIP, `helmet_probe.npz`, Qwen, Whisper), `configs\demo.yaml` and the three Warehouse_010 recordings. Do not install any other Hailo tool (ASUS's UGen Utility
   brings its own HailoRT and would change the driver and firmware). After `-Mode demo` runs, remove what the old modes left behind:
   `... -Stick E:\sayguard -Step Clean -DryRun` lists it, then the same without `-DryRun` deletes it. The step refuses while the service does not run
   `configs\demo.yaml`. It removes, from `%ProgramData%\SayGuard`: `videos\streams`, `videos\site\Warehouse_009`, `datasets`, `models\site_yolov8s_r544.hef`, `state-demo_helmet` and
   `state-demo_warehouse`; and from `C:\Program Files\SayGuard\configs`: `demo_helmet.yaml` and `demo_warehouse.yaml` (and their `.previous`).
   It keeps `videos\site\Warehouse_010`.
   On the day: only the dashboard on screen (`http://127.0.0.1:8000`, one browser tab, F11 for full screen), every other program closed, Windows
   "Do not disturb" on and the antivirus in silent mode, so that nothing pops up. Turning the laptop on takes three steps: plug in the chip, switch on,
   and when the service is up open the dashboard.
5. **The chip:** plug the UGen300 in as described above. The status page names what is missing (driver, models, chip).
   If the service started before you plugged in the chip, wait for Device Manager to show `UGen300 USB AI Accelerator`.
   With the driver and detector HEF in place and no cameras configured, SayGuard checks once per second whether a retry is due. It should connect on its own.
   If Status still shows a missing chip after a minute, run `Restart-Service sayguard` in an administrator PowerShell and check again.
   This late-plug case has only been tested with a simulated device.
6. **The cameras:** 13 of the 16 cameras of `configs\demo.yaml` are streams from laptop 1 (`192.0.2.1`, port 8554); the other 3 play the
   Warehouse_010 recordings in `%ProgramData%\SayGuard\videos\site\Warehouse_010\`. Check the cable end to end on laptop 2:
   `Test-NetConnection 192.0.2.1 -Port 8554` must say `TcpTestSucceeded : True`. If it says False, unplug the cable at both ends and plug it in again.
7. **The dashboard** is opened on laptop 2's own screen only: `http://127.0.0.1:8000`; set the PIN there, in the first-run wizard. Laptop 1 does not log in
   and LAN access stays off, so there is nothing to open in the firewall.
   **After a cold start** the service starts with a delay, about 3 to 4 minutes, and then loads the chip: leave laptop 2 alone and wait
   until the page answers.

Notes: run the network step on the laptop's own screen, with the cable plugged in and laptop 1 switched on (a wired
adapter that is not up is not found), because it changes the address the adapter has. The Windows Update pause counts 35 days from the day
it is set: run `-Step Updates` again within 35 days before 12/19, and look that Settings says "paused until".

`-DryRun` on any step prints what it would do and changes nothing. `-Step` takes one or several steps, for example `-Step Power,Updates`.

### Not done here

- There is one UGen300 for the whole team. Since 11/25 it has been on laptop 2.
- The script has not been run on a re-imaged laptop (the issue does not ask for it); the three laptop steps and the lid setting
  were tried in a clean Windows 11 VM only, and a VM has no lid.
