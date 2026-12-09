English | [繁體中文](INSTALL.zh-TW.md)

# Installing on a customer's PC

This guide covers the SayGuard installer on Windows 11 x64, its pre-install checks and service test,
reinstallation and removal, and the ASUS UGen300 driver and HailoRT.

## The installer, step by step

These screenshots come from a Windows 11 laptop that had never had SayGuard, installing from a USB stick; the whole run takes about three
minutes. That laptop had no UGen300 plugged in, so the note in step 2 says "No UGen300 was found".

1. **Have two files ready:** the SayGuard setup program and the UGen300 driver downloaded from ASUS (a zip; no need to
   unpack it). A USB stick or the PC's own disk both work.

   ![The driver zip and the SayGuard setup on a USB stick](img/install/install_01_usb.png)

2. **Run `SayGuard_Setup_<version>.exe`.** It first reminds you to plug the UGen300 into a USB-C port on the PC itself,
   not through a hub. You can install before the UGen300 is plugged in and plug it in later.

   ![The note before installing](img/install/install_02_before.png)

3. **Accept the licence and keep the default folder**; press Next.

4. **Choose the UGen300 driver.** If you have not downloaded it yet, press **Open the ASUS download page**, download the
   Windows 11 version under Driver, then press **Browse...** and pick the zip. The setup checks that it is the right file.

   ![Choosing the driver downloaded from ASUS](img/install/install_03_driver.png)

5. **Read the note:** Windows is about to ask whether you trust Hailo, the maker of the UGen300's chip.

   ![Windows will ask you something](img/install/install_04_windows_will_ask.png)

6. **Tick "Always trust software from Hailo Technologies LTD" and press Install.** The question can open behind the setup
   window; look for it on the taskbar. If you press "Don't install", the chip will not work, but you can run the setup again.

   ![Windows Security: trust Hailo and install](img/install/install_05_trust_hailo.png)

7. **Wait for the progress bar.**

   ![Installing the UGen300 driver](img/install/install_06_progress.png)

8. **Set a PIN.** When it is done the browser opens SayGuard (there is also a **SayGuard Dashboard** shortcut on the
   desktop) and the setup wizard appears the first time. Set an admin PIN of 6 to 12 digits; changing rules or cameras
   needs a login with it from then on. Then follow the wizard: cameras, safety mode, rules and the alarm sound.

   ![Setup wizard, step 1: the admin PIN](img/install/install_07_wizard_pin.png)

The sections below explain what each step does and how the driver is checked.

## Reinstall, upgrade and uninstall (the SayGuard installer)

- **Reinstall or upgrade:** run the new setup over the old one (same AppId). It stops the service, replaces the program
  files and starts the service again. `%ProgramData%\SayGuard` is not touched: the cameras (`local.yaml`), rules, alerts,
  snapshots, PIN and sessions stay. Tested for the same version (0.1.0 over 0.1.0); an upgrade between versions is not tested.
- **Uninstall** (Settings > Apps, or the Start-menu shortcut): stops and removes the service, removes the firewall rule, the
  program folder, the shortcuts and the `OLLAMA_HOST` value the installer set. It then asks whether to delete the data folder
  too; **the default answer is Yes (delete)**, because the folder holds the alert pictures (they show people) and the camera
  settings (with encrypted passwords). A silent uninstall (`/VERYSILENT`) deletes it too; add `/KEEPDATA` to keep it.
- **Kept on purpose:** the ASUS UGen300 driver and HailoRT, because other software may use them. To remove them: Settings >
  Apps > HailoRT > Uninstall, then in an administrator prompt `pnputil /enum-drivers`, find the one published by Hailo and run
  `pnputil /delete-driver <oemNN.inf> /uninstall`. The copy of the HailoRT installer in `%ProgramData%\SayGuard-HailoRT`
  stays as well, with HailoRT.

## Pre-install check (the SayGuard installer)

`installer/precheck.ps1` runs on the installer's first page, before anything is changed, and needs no Python.
It stops the install, saying why in plain words, when the PC is not Windows 11 64-bit, or when the system drive has less than
18 GB free (14 days of alert pictures at 0.9 GB a day, plus the program and models; the 14 days are `retention_days` in
`configs/product.yaml`). It only warns about less than 8 GB of RAM, another HailoRT version, a UGen300 that is missing or
still in Loader mode. It always reminds the owner to plug the UGen300 into a USB-C port on the PC itself, not through a hub;
SayGuard does not detect the port or a hub, so it never reports that check as passed. With `/VERYSILENT` a fatal finding ends
the setup with exit code 1 and the reason is in the `/LOG` file. Run it by hand:
`powershell -NoProfile -ExecutionPolicy Bypass -File installer\precheck.ps1`.

## Does SayGuard work as a service? (C3, #54)

`installer/test_service.ps1` answers it on a PC where SayGuard is installed. Run it in an administrator PowerShell with the UGen300
plugged in and free (no other program using it) and one RTSP camera on the air (laptop 1's fake cameras)
that SayGuard already has in its settings:
`powershell -NoProfile -ExecutionPolicy Bypass -File installer\test_service.ps1 -Log C:\temp\c3.txt`.
It registers the service if it is not there, starts it, and prints PASS, FAIL or SKIP for: the service answers; it is LocalSystem in
Session 0; `detector_state.code` is `ok`; at least one camera is online; the events database in `%ProgramData%\SayGuard\state-product`
has content. Then it stops the service and runs `hailortcli scan` to see that another program gets the chip, and removes the service
if it registered it. A service that was already registered (the one the SayGuard installer registers) is left stopped, never removed:
start it again with `Start-Service sayguard`. Do not add `-Remove` on a laptop that has the installed SayGuard: it deletes that service too.
If the service account cannot work, the answer is not "fix the script" but the fallback in #54: start SayGuard at sign-in with the
task scheduler and set the demo laptop to sign in by itself. `-DryRun` only prints the plan.

## UGen300 driver and HailoRT

The driver is not ours to redistribute, so the SayGuard installer does not contain it. The owner downloads ASUS's
package, and we check it is the file we tested before installing it.

### The package

From the [ASUS UGen300 support page](https://www.asus.com/motherboards-components/ai-accelerator/ugen/ugen300-usb-8g/helpdesk_download?model2Name=UGen300-USB-8G),
Windows 11 64-bit, "Driver Package", version 5.3.2, dated 2026/05/18 on the page (checked 2026-11-16):

| File | Size (bytes) | SHA-256 |
| --- | --- | --- |
| `UGen300_USB_5.3.2_driver_Windows_amd64.zip` | 159,439,462 | `19A7DF7F74307F97D07DABA54F71D1C84AFC7C0B4DE5AB77B1357F666C80A64B` |
| `HailoRT_5.3.2_windows_installer.msi` (the only file in the zip) | 161,652,736 | `88D503616C70497E0B72F58483D7199F84F82E661B721F7979C74024E1D9D43F` |

The zip's SHA-256 is the one the ASUS page shows. The MSI has a valid Authenticode signature by
Hailo Technologies LTD. Inside it:

- `driver\hailo10h_usb\hailokm_usb.inf`: the UGen300 USB driver. Signed by **Hailo Technologies LTD only**,
  which is why Windows asks whether to trust Hailo.
- `driver\hailo10h\hailokm.inf`: the PCIe driver, signed by Microsoft's Windows Hardware Compatibility Publisher.
  No prompt.

### Install

From a 64-bit administrator PowerShell at the desktop:

```powershell
powershell -ExecutionPolicy Bypass -File installer\driver\install_driver.ps1 -Path <the ASUS zip or the MSI>
```

`install_driver.ps1` is a prototype of what the SayGuard installer will do. It:

1. checks the SHA-256 and the signature;
2. stops if HailoRT 5.3.2 and the USB driver 5.3.2.0 are already there, and refuses to touch another HailoRT version.
   This check only looks at the uninstall entry and the driver store, not at whether the service runs. If Windows does
   not trust Hailo, it still exits 0 but prints a note that the next Hailo driver install will ask again;
3. unpacks the MSI in its own temporary folder and, if Windows does not trust Hailo yet: removes any USB driver package
   already in the store (so that Windows really asks), adds the USB driver, so that Windows asks once, and checks that
   Windows now trusts Hailo. Nothing is written to `C:\ProgramData` before this step succeeds. If it fails and a USB
   driver package was installed before, the message says it was removed; it comes back when a later run succeeds. If
   Install was pressed with "Always trust" unticked, the package stays when the machine had a USB driver before the run
   and is taken out again when it did not; either way the script exits 3. This also applies with `-Force` (or a missing or different USB driver) on a machine
   where HailoRT is installed but Hailo is not trusted: the working USB driver is removed before the prompt, so
   declining leaves the machine without one;
4. keeps a copy of the MSI in `C:\ProgramData\SayGuard-HailoRT\`: Windows Installer remembers where the MSI was
   installed from and needs it again to repair HailoRT, so this copy must stay. It is not in `C:\ProgramData\SayGuard\`
   because that folder is the SayGuard data folder (`SAYGUARD_WORK`, [INTERFACES.md](INTERFACES.md)), which the
   SayGuard uninstaller deletes; the SayGuard uninstaller should keep `SayGuard-HailoRT` while HailoRT is installed.
   The folder is handled like the data folder, except that Users may read it (it only holds the public MSI): if it
   exists and it or anything in it is owned by or can be changed by someone other than Administrators and SYSTEM, is a
   link, or cannot be read, it is renamed to `SayGuard-HailoRT.untrusted-<time>`; a new
   one is created with a call that fails if it already exists, set so that only Administrators and SYSTEM can change it
   (Users can read), and checked to be empty. Uninstalling HailoRT does not remove this folder;
5. removes the separate driver package again and runs the MSI silently with every component. The MSI's SHA-256 is
   checked again before each msiexec call (the unpack in step 3, and here before the driver is removed). If anything
   fails after the removal and the machine had a USB driver before the run, the script adds the 5.3.2 USB driver
   package from this MSI (which may not be the version that was removed); a machine that had none gets none. After a failure in step 5, Hailo stays trusted and `SayGuard-HailoRT` keeps the
   MSI; a machine that had no USB driver before has none (the package step 3 added is removed for the MSI);
6. checks the result.

Only one run at a time: a second one exits with code 5.

With `-Force`, or when HailoRT 5.3.2 is installed but the USB driver is missing, step 5 runs the MSI on top of the
installed product. `ADDLOCAL=ALL` makes Windows Installer run its USB driver step again (the MSI log of scenario 4 shows
`Feature: CM_C_driver_usb; Installed: Local; Request: Local; Action: Local` and `UsbDriverInstall` running).

The same steps by hand:

```powershell
msiexec /a HailoRT_5.3.2_windows_installer.msi /qn TARGETDIR=C:\hailo_unpacked
pnputil /add-driver C:\hailo_unpacked\HailoRT\driver\hailo10h_usb\hailokm_usb.inf /install
#   the prompt below appears; leave "Always trust" ticked and press Install
pnputil /enum-drivers                         # find the oemNN.inf whose original name is hailokm_usb.inf
pnputil /delete-driver oemNN.inf /uninstall
msiexec /i HailoRT_5.3.2_windows_installer.msi /qn /norestart ADDLOCAL=ALL
```

| Exit code | Meaning |
| --- | --- |
| 0 | installed, or already installed |
| 1 | wrong usage: not an administrator, 32-bit PowerShell, running as SYSTEM or in session 0 (a service), file missing. `powershell.exe` itself also exits 1 when it cannot start the script; the printed message tells them apart. Without `-Path`, PowerShell asks for it and waits unless it was started with `-NonInteractive` (then exit 1), so a caller without a window should pass `-NonInteractive` |
| 2 | not the file we checked (SHA-256 or signature), or the kept MSI changed |
| 3 | Windows does not trust Hailo: the prompt was declined, Windows reported that nobody could answer it, or "Always trust" was unticked |
| 4 | pnputil failed for another reason |
| 5 | msiexec failed (its log is in the log folder), or another installation or another run of the script is running |
| 6 | msiexec reported success, but HailoRT or the driver is missing afterwards |
| 7 | unexpected error (the message and the log folder are printed); also: `SayGuard-HailoRT` could not be renamed aside or created, files appeared in it while it was created, or the MSI (with the right SHA-256) has no USB driver |
| 8 | another HailoRT version is installed; upgrading is not tested, so the script stops |
| 9 | `-CheckOnly` (changes nothing, needs no `-Path`): HailoRT 5.3.2 or its USB driver is not installed, so an install is needed. `-AcceptDifferentPackage` goes on after the owner was warned that the file is not the package we checked |
| 3010 | installed; Windows asks for a restart |

The prompt is Windows Security's "Would you like to install this device software?" (on zh-TW Windows:
「您要安裝此裝置軟體嗎?」, name「ASUS 通用序列匯流排裝置」), publisher Hailo Technologies LTD.
"Always trust software from Hailo Technologies LTD" is ticked by default. Ticking it and pressing Install adds
Hailo's certificate to the computer's Trusted Publishers (`Cert:\LocalMachine\TrustedPublisher`, thumbprint
`4F30BED6FEBB3B569D21C11A67F4C02328BB2DDC`), so Windows does not ask again for drivers Hailo signs with that
certificate. Pressing Install with it unticked installs the driver this once but trusts nothing, so the next driver
install asks again; the script then stops with exit code 3.

Things to tell the owner:

- The prompt can open **behind** the installer window, without keyboard focus. It shows on the taskbar.
- It waits, with no time limit. In our test it stayed open for 16 minutes until we answered, and the install waited
  the whole time. An installer that runs the script hidden must show that it is waiting for this prompt.
- The SayGuard installer has to run this step at the desktop, as the person answering. Run as SYSTEM
  (a service, a scheduled task), Windows cannot ask and the install fails; the script refuses with exit code 1. Over
  SSH, or on a desktop nobody is looking at (a disconnected remote session), it is not tested what happens: the script
  exits 1 if the session is session 0, pnputil may report that nobody could answer (exit code 3), or the prompt waits.
  An installer that wraps the script cannot tell a waiting prompt from a hang.
- The script must run in 64-bit PowerShell; in 32-bit PowerShell it stops with exit code 1. `installer/sayguard.iss`
  uses Inno Setup's 64-bit install mode (`ArchitecturesInstallIn64BitMode`), in which
  `{sys}\WindowsPowerShell\v1.0\powershell.exe` would start the 64-bit PowerShell; only a 32-bit installer needs
  `%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe`. Not tested: the script is not wired into
  `sayguard.iss` yet.
- Closing the window while the script runs leaves its temporary folder in `%TEMP%`; the next run removes it.

Why the script asks first instead of just running the MSI: a plain `msiexec /i … /qn` also shows the prompt (1a below)
and succeeds when Install is pressed. But when the prompt is declined, the MSI only says 1603, which also covers every
other failure. Asking first lets the script tell the owner exactly what happened, check that "Always trust" was ticked
before the long install starts, and remove the driver package before the MSI adds it, which is the order that worked on
the machine with the UGen300 attached (see [UGEN300.md](UGEN300.md)).

### What we tested

All in a clean Windows 11 Pro VM (VirtualBox 7.2.0, zh-TW, version 26H2, OS build 26300.9457), **without a UGen300
plugged in**. Each scenario starts from the same clean snapshot (the one made for C0, #45), with the MSI copied to the VM and an administrator
PowerShell open at the desktop, except those marked "On that machine", which continue on the machine of the row above.
`step.ps1` (row 4) is a small logging wrapper around the command shown.

| # | Scenario | Result |
| --- | --- | --- |
| 1a | `msiexec /i … /qn /norestart ADDLOCAL=ALL` from an administrator PowerShell at the desktop | Even with `/qn`, the MSI's driver step runs `pnputil /add-driver … /install` and Windows shows the trust prompt. Answered "Don't install": pnputil `0xE0000243` (publisher not trusted), MSI rolls back, exit **1603**; nothing is left behind. Answered Install with "Always trust" ticked: MSI **0**, Hailo added to Trusted Publishers. Answered Install with it unticked: MSI **0**, Hailo **not** added. |
| 1b | The same command as SYSTEM, no desktop (see below) | No prompt. pnputil `0xE0000242` (trust not established), MSI rolls back, exit **1603**. |
| 2 | Unpack, `pnputil /add-driver … /install`, press Install, `pnputil /delete-driver oemNN.inf /uninstall`, then the MSI | pnputil 0, delete 0, MSI **0**. |
| 3 | Unpack, add the driver and trust Hailo as in 2, then the MSI **without** deleting the driver | MSI **0**: inside the MSI pnputil returned 0. We did not see the exit code 259 failure recorded in [UGEN300.md](UGEN300.md); see below. |
| 4 | The same MSI again on top of the installed 5.3.2 (`step.ps1 install` again: `msiexec /i … /qn /norestart ADDLOCAL=ALL /l*v <log>`) | Windows Installer runs it as a repair ("Configuration completed successfully"), exit **0**. |
| 5 | `install_driver.ps1` from the zip, then `msiexec /fa {8B45A73A-813F-5FEC-A362-F761623E2CA2} /qn` (repair) | Repair exit **0**, source found in `C:\ProgramData\SayGuard\driver\`. |
| 6 | On that machine: `install_driver.ps1 -Force`; then `pnputil /delete-driver oemNN.inf /uninstall` and `install_driver.ps1` again | Both exit **0**; each time the MSI's `UsbDriverInstall` ran (pnputil 0) and the USB driver was in the driver store afterwards. |
| 7 | `install_driver.ps1` from the zip; answered "Don't install" | Exit **3**: "The prompt was answered 'Don't install' (pnputil 0xE0000243)". Nothing installed. |
| 8 | On that machine: again, and pressed Install with "Always trust" unticked | pnputil added the package; Hailo was still not trusted, so the script removed it again. Exit **3**. |
| 9 | On that machine: from 32-bit PowerShell (`SysWOW64`), from a PowerShell that is not elevated, and as SYSTEM from a scheduled task | Each exit **1**, with the message for that case. |
| 10 | From the snapshot: a standard user creates `C:\ProgramData\SayGuard\driver\` with a file in it; the USB driver is added with "Always trust" unticked (in the store, Hailo not trusted); then `install_driver.ps1`, Install with it ticked | The script removed the package, the prompt appeared, exit **0**. The folder's owner is Administrators, inherited permissions are off, Administrators and SYSTEM have full control and Users only read; the user's file is gone. |
| 11 | On that machine: `install_driver.ps1` again; then with `-Path` pointing at another file | **0** ("already installed. Nothing to do"); **2** (SHA-256 does not match). |
| 12 | From the snapshot: a standard user creates `C:\ProgramData\SayGuard\driver\` with a file in each folder; the USB driver is added with "Always trust" unticked; `install_driver.ps1` starts in a second window and waits at the prompt; a second run starts in the first window; then the prompt is answered "Don't install" | The second run exits **5** ("already running in another window"). The first exits **3**, saying that the USB driver package installed before was removed. |
| 13 | On that machine: `install_driver.ps1`, Install with "Always trust" ticked; then again | **0**, then **0** ("already installed"). Both `C:\ProgramData\SayGuard` and its `driver` folder: owner Administrators, inherited permissions off, Administrators and SYSTEM full control, Users only read. The user's file in `driver` is gone; the one in `SayGuard` is left. |
| 14 | From the snapshot: a standard user creates `C:\ProgramData\SayGuard-HailoRT\` and `C:\ProgramData\SayGuard\`, with a file in each; the USB driver is added with "Always trust" unticked; `install_driver.ps1`, answered "Don't install" | Exit **3**, saying that the USB driver package installed before was removed. `SayGuard-HailoRT` still holds only the user's file: nothing was written to `C:\ProgramData`. |
| 15 | On that machine: the USB driver is added again with "Always trust" unticked; `install_driver.ps1`, Install pressed with it unticked | Exit **3**: "The USB driver package stays installed; HailoRT was not installed". The package is in the driver store afterwards; Hailo is not trusted. |
| 16 | On that machine: `install_driver.ps1`, Install with "Always trust" ticked | Exit **0**. The script renamed the user's folder to `SayGuard-HailoRT.untrusted-20261117-190237` (the user's file is still in it) and made a new `SayGuard-HailoRT`: owner Administrators, inherited permissions off, Administrators and SYSTEM full control, Users only read; it holds only the MSI. `C:\ProgramData\SayGuard` was not touched (owner still the standard user). |
| 17 | On that machine: `install_driver.ps1` again; then `msiexec /fa {8B45A73A-813F-5FEC-A362-F761623E2CA2} /qn` (repair) | **0** ("already installed"); repair **0**, its log: `Resolved source to: 'C:\ProgramData\SayGuard-HailoRT\'`. |
| 18 | From the snapshot, no USB driver before: a standard user creates `C:\ProgramData\SayGuard-HailoRT\locked\` with a file in it and removes every permission on `locked` except their own (Administrators cannot list it); `install_driver.ps1`, answered "Don't install" | Exit **3** ("The prompt was answered 'Don't install'"), without the "was removed" sentence. No USB driver, Hailo not trusted. |
| 19 | On that machine: `install_driver.ps1`, Install pressed with "Always trust" unticked | Exit **3**. The script added the package, then took it out again ("Hailo is not trusted, so it is taken out again"); no USB driver afterwards. |
| 20 | On that machine: `install_driver.ps1`, Install with "Always trust" ticked | Exit **0**. The folder with the unreadable `locked` was renamed to `SayGuard-HailoRT.untrusted-20261117-193007`; the new `SayGuard-HailoRT` has the same owner and permissions as in row 16 and holds only the MSI. |
| 21 | On that machine: `install_driver.ps1 -Force`; then again without it; then `msiexec /fa {8B45A73A-813F-5FEC-A362-F761623E2CA2} /qn` | **0** ("Windows already trusts Hailo", the folder made in row 20 was kept, the MSI ran again); **0** ("already installed"); repair **0**, source `C:\ProgramData\SayGuard-HailoRT\`. |
| 22 | From the snapshot, no USB driver before: the same `locked` folder as in row 18; `install_driver.ps1`, Install with "Always trust" ticked (no "Don't install" or unticked run first) | Exit **0**. The folder was renamed to `SayGuard-HailoRT.untrusted-20261117-195728` (still owned by the standard user, `locked` still in it); the new `SayGuard-HailoRT` has the same owner and permissions as in row 16 and holds only the MSI. |
| 23 | On that machine: `install_driver.ps1 -Force`; then again without it; then `msiexec /fa {8B45A73A-813F-5FEC-A362-F761623E2CA2} /qn` | **0** (the folder made in row 22 was kept, the MSI ran again); **0** ("already installed"); repair **0**, source `C:\ProgramData\SayGuard-HailoRT\`. |
| 24 | From the snapshot, the same as row 22 | Exit **0**, the folder renamed to `SayGuard-HailoRT.untrusted-20261117-202108`. |
| 25 | On that machine: `install_driver.ps1 -Force`; then again without it; then count the `sayguard-driver-*` folders in the administrator's `%TEMP%` | **0** (folder kept); **0** ("already installed"); no work folder left. |

Rows 5 and 6 ran an earlier version of the script, before it removed packages already in the store (step 3), set the
folder's permissions and re-added the driver after an MSI failure. Rows 7 to 11 ran the version before the last
changes (locking `C:\ProgramData\SayGuard` too, the hash check before each msiexec call, one run at a time, putting
back only a driver that was there before). Rows 12 and 13 ran the version before the MSI copy moved out of
`C:\ProgramData\SayGuard\driver\` (that version locked `C:\ProgramData\SayGuard`, which the current one no longer
touches, and kept the copy before asking). Rows 14 to 25 name the commit whose script they ran: rows 14 to 17 ran
d1fc64f (without checking the folder itself before looking inside it, adding the driver back after any failure in
step 5, and everything listed next); rows 18 to 21 ran ba10a66 (without adding the driver back after Ctrl+C, the more
careful cleanup of old temporary folders, stopping at once on msiexec 1641, reading the folder owner as a SID);
rows 22 and 23 ran cb3f186 (without deleting work folders only when they hold no link, and still trying a restore
after a successful run); rows 24 and 25 ran 538113c, the current script logic (the repair of row 23 was not run
again; later commits changed only comments and docs). On the current version, "Don't install", Install with "Always trust" unticked, and a machine that
already had the USB driver were not run again; rows 14, 15, 18 and 19 are the latest runs of those paths.

How 1b was run: from the administrator PowerShell, a scheduled task running as SYSTEM ran the same msiexec command.
We started it through a small logging wrapper script; this is the equivalent without the wrapper:

```powershell
$a = New-ScheduledTaskAction -Execute msiexec.exe -Argument '/i C:\temp\HailoRT_5.3.2_windows_installer.msi /qn /norestart ADDLOCAL=ALL /l*v C:\temp\msi.log'
Register-ScheduledTask -TaskName msi-as-system -Action $a -User SYSTEM -RunLevel Highest
Start-ScheduledTask -TaskName msi-as-system      # then read C:\temp\msi.log and (Get-ScheduledTaskInfo msi-as-system).LastTaskResult
```

Why 3 differs from UGEN300.md: the MSI's script counts the UGen300 devices present before and after
(`instanceFilter='USB\VID_0B05&PID_1D6F*'`; both 0 here). Without a board there is no device for pnputil to bind, so
it returns 0. The note in UGEN300.md comes from a machine with the UGen300 attached, so we think the 259 failure needs
the device present. We have not confirmed that. The script keeps the delete step because that order worked on real
hardware. With a board attached, `/delete-driver /uninstall` also takes the driver off the device until the MSI puts it
back, and it may ask for a restart (the script then exits 3010); this is not tested yet.

### Detecting an installed HailoRT

- Uninstall entry: `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{8B45A73A-813F-5FEC-A362-F761623E2CA2}`,
  `DisplayName` `HailoRT`, `DisplayVersion` `5.3.2`, `InstallLocation` `C:\Program Files\HailoRT\`.
  Look it up by `DisplayName`: another version has another product code.
- Files in `C:\Program Files\HailoRT\` (`bin\hailortcli.exe`, `bin\libhailort.dll`, `bin\hailo-ollama.exe` and more);
  `C:\Program Files\HailoRT\bin\` is added to the machine `PATH`.
- Driver store: `pnputil /enum-drivers` or `Get-WindowsDriver -Online` lists `hailokm_usb.inf` (provider ASUS,
  5.3.2.0) and `hailokm.inf` (provider Hailo Technologies).
- Service `hailo_usb_service` ("Hailo USB Service"), start type Automatic. It runs right after the install; after a
  restart without a board it was stopped.
- `HKLM\SOFTWARE\Hailo\HailoRT` only holds GStreamer plug-in settings, no version.

### Does `ADDLOCAL=ALL` start hailo-ollama?

**No, at least without a UGen300 attached.** After the install and after a restart there was no hailo-ollama
service, scheduled task, Run entry or Startup shortcut, no hailo-ollama process, and nothing listening on port 8000 or
11434. With a board attached this was not checked.

But when it is started without `OLLAMA_HOST` set, `hailo-ollama.exe` listens on **0.0.0.0:8000** (all networks;
its log: `Using 'OLLAMA_HOST' server connection: 0.0.0.0:8000`). The MSI does not set `OLLAMA_HOST`. We started
`C:\Program Files\HailoRT\bin\hailo-ollama.exe` by hand for 8 seconds and looked at `Get-NetTCPConnection -State Listen`
and `Get-NetFirewallRule`. Windows Firewall asked whether to allow hailo-ollama ("publisher: unknown") on public and
private networks; while that question was still open, Windows had already added two inbound **Block** rules for it
(TCP and UDP, public profile). So whatever starts hailo-ollama has to set `OLLAMA_HOST=127.0.0.1:<port>`, with a port
other than 8000: the SayGuard dashboard uses `127.0.0.1:8000` (`installer/sayguard.iss`), and an unconfigured
hailo-ollama would take the same port. SayGuard uses HailoRT GenAI in its own process. The installer
sets `OLLAMA_HOST` to `127.0.0.1:11434` if the machine has no value for it. The MSI check above was run without a board.

### Trusting Hailo in advance (recorded, not used)

It works. From the clean snapshot we unpacked the MSI, took the signer certificate from the USB driver's catalog,
imported it, and ran the MSI as SYSTEM (no desktop, nobody to answer, as in 1b):

```powershell
$sig = Get-AuthenticodeSignature C:\hailo_unpacked\HailoRT\driver\hailo10h_usb\hailokm_usb.cat
[IO.File]::WriteAllBytes('C:\temp\hailo-signer.cer', $sig.SignerCertificate.Export('Cert'))
Import-Certificate -FilePath C:\temp\hailo-signer.cer -CertStoreLocation Cert:\LocalMachine\TrustedPublisher
```

The certificate is Hailo Technologies LTD, thumbprint `4F30BED6FEBB3B569D21C11A67F4C02328BB2DDC`. There was no prompt
and the MSI returned **0**. This is the same store entry that ticking "Always trust" in the prompt creates.

We do not do this in the installer: trusting a third-party publisher for the owner is a security decision
that should be theirs, made in Windows' own prompt.

### Not tested yet

- With a UGen300 plugged in: the 259 failure, binding to the device, removing the driver from a bound device, the
  firmware update.
- Upgrading from another HailoRT version (the script stops with exit code 8), and uninstalling.
- These script paths were never triggered: exit codes 8 and 3010, pnputil 259, msiexec 1618 and 1641, another
  installation running, an MSI failure after the driver package was removed (the script then adds the 5.3.2 package
  when the machine had a USB driver before), a link in place of `SayGuard-HailoRT`, the MSI being replaced between the
  hash check and msiexec, the script over SSH, and Ctrl+C or closing the window.
- Whether other HailoRT versions also register as `HailoRT` (the script relies on that name to find them), and a
  per-user HailoRT install: the script only looks in HKLM, so one registered only under HKCU is not seen.
- HailoRT installed from another source (not by this script) and then `-Force` or a missing driver: the MSI's source
  would then be wherever that install came from.
- A `hailokm_usb.inf` from another vendor in the driver store: the script removes every package with that original
  name. The same goes for a UGen300 USB driver of another version, newer ones included: without a HailoRT entry the
  script does not stop with exit 8, it replaces that driver with 5.3.2.
- Programs using the chip while the script runs (the SayGuard service, hailo-ollama, Hailo's own USB service): the
  script stops none of them before removing the driver or running the MSI over an installed HailoRT. Whoever calls it
  (C7, #51) should stop them first.
- Closing the prompt with its X instead of "Don't install": the pnputil code was not checked, and may end as exit 4
  instead of 3.
- Ctrl+C while the prompt is open, or a removal in step 3 that fails half way: a driver that was there before may be
  gone, without the "was removed" sentence.
- Exit 3010 after msiexec 1641 (Windows restarting by itself): the script stops without checking the install; run it
  again after the restart.
- Tampering by the same user: steps 1 to 3 work in the administrator's `%TEMP%`, which that user's own programs
  (not elevated) can also write to. The hash check before `msiexec /a` does not protect against a file swapped there
  in between; only the copy in `SayGuard-HailoRT` is protected. The script checks for links before deleting its work
  folders, but a link made between that check and the delete would still be followed.
- A full disk: a zip input needs roughly 800 MB free (zip, its contents, the staged copy, the unpacked MSI and the
  kept copy); the script does not check, and a full disk shows as exit 5 or 7.
- A program run by a standard user that creates the `Global\SayGuardDriverInstall` lock first: every run would then
  fail (exit 5, or 7 if Windows refuses access to the lock) while that program keeps it open.
- Windows 11 builds other than 26300 and languages other than zh-TW (the prompt's wording differs; the script only
  looks at exit codes).
