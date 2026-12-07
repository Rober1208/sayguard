English | [繁體中文](CAMERAS.zh-TW.md)

# Fake cameras and decode checks

Two scripts for working without real cameras or an NVR:

- `scripts/fake_cameras.py` serves RTSP streams under the URLs of common camera brands, so
  SayGuard's camera dialog connects to them with its brand presets. It is the development and
  test bench, and in the final it runs on demo laptop 1, which streams to laptop 2.
- `scripts/check_codecs.py` checks the FFmpeg inside OpenCV (the one SayGuard decodes with):
  licence, H.264/H.265 decoding, RTSP transport, and the CPU cost of reading many H.265 streams.

mediamtx (MIT licence) serves the RTSP streams; one FFmpeg process per channel publishes into it.
Neither mediamtx nor this FFmpeg goes into the SayGuard installer.

## 1. Tools (once)

| Tool | Where from | Put it in |
|---|---|---|
| mediamtx (tested: v1.21.3) | [github.com/bluenviron/mediamtx/releases](https://github.com/bluenviron/mediamtx/releases), e.g. `mediamtx_v1.21.3_windows_amd64.zip` | `<work dir>/tools/mediamtx/mediamtx.exe` |
| FFmpeg with libx264 and libx265 (bench only) | any such build, e.g. [BtbN FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds/releases) `ffmpeg-n8.1-latest-win64-gpl-8.1.zip`, or `winget install Gyan.FFmpeg` | `<work dir>/tools/ffmpeg/bin/ffmpeg.exe`, or on `PATH` |

The work dir is `SAYGUARD_WORK` (default `D:/ugen-work`, see [SETUP.md](SETUP.md)). Both scripts
look for each tool in this order: `--ffmpeg` / `--mediamtx`, then the variables
`SAYGUARD_FFMPEG` / `SAYGUARD_MEDIAMTX`, then `PATH`, then the work dir's `tools/` folder.
`PATH` comes first: on a PC where an FFmpeg without libx264/libx265 is on `PATH` (for example
the LGPL build an installed SayGuard uses, section 10), the bench refuses to start and says
so; point it at the bench build with `--ffmpeg` or `SAYGUARD_FFMPEG`.
The mediamtx zip holds `mediamtx.exe` at its top; the FFmpeg zip unpacks into a folder named
after the build (e.g. `ffmpeg-n8.1-latest-win64-gpl-8.1/bin/ffmpeg.exe`): rename that folder to
`tools/ffmpeg` so that the path in the table holds.
The bench FFmpeg is a GPL build because the x264/x265 encoders are GPL; it only makes test
streams and is never shipped. The two scripts need only Python with
`pip install opencv-python numpy pyyaml psutil` (psutil for the load measurement); the full
`requirements.txt` includes them.

The first time mediamtx (or, for the brands served through the proxy, Python) listens on the
network, Windows Firewall asks whether to allow it. When another PC (laptop 2) must connect,
allow it on the type of network laptop 2 comes through (Windows counts a network it cannot
identify, such as a direct cable, as public); local use works either way. If the question was
cancelled, or the program was allowed on private networks only, Windows may have saved rules
that block it (in the second case on public networks) and does not ask again: find them under
the inbound rules of Windows Defender Firewall (`wf.msc`), usually two per program (TCP and UDP),
and delete them or change them to allow. Rules are per program: look at each rule's program path.
`python.exe` and `pythonw.exe` are separate programs, and with a venv the program listening is
the Python the venv was made from, not the venv's `Scripts\python.exe`. While the fake cameras
run, this shows the program that listens on the RTSP port (`--port`, default 8554):

```powershell
Get-NetTCPConnection -LocalPort 8554 -State Listen | ForEach-Object { (Get-Process -Id $_.OwningProcess).Path }
```

## 2. Quick start

The work dir defaults to `D:/ugen-work`. On a PC without a D: drive, set another one first with
`setx SAYGUARD_WORK C:/sayguard-work`, then close the terminal and open new ones for the steps
below: `setx` does not change terminals that are already open (a terminal inside an editor such
as VS Code needs the whole editor restarted). `echo $env:SAYGUARD_WORK` shows the value a
terminal has.

```powershell
python scripts/fake_cameras.py --brand hikvision --channels 4 --codec h265 --user admin --password demo-pass
# in a second terminal:
python scripts/check_codecs.py                                        # licence, decoders, transport
python scripts/fake_cameras.py --status
python scripts/fake_cameras.py --stop cam3
python scripts/fake_cameras.py --start cam3 --codec h264              # back, now as H.264
python scripts/check_codecs.py --grab --user admin --password demo-pass   # one PNG per camera: H.265 and H.264
python scripts/fake_cameras.py --shutdown                             # or Ctrl+C in the first terminal
```

At start the script prints every channel's main and sub-stream URL with this PC's address. In
SayGuard's camera dialog (part of the CCTV integration, `sayguard/cctv.py`) choose the brand and
enter that address with port 8554 (`192.0.2.10:8554`; the presets default to 554, so either type
the port or run with `--port 554`), then the user, the password and the channel. For all the
channels at once, press “List NVR channels” instead of choosing a channel (B9, #36): it checks the
user and password once, shows a picture of each channel, and adds the ticked ones together. Any RTSP player
such as VLC opens the printed URL directly. Without `--user`/`--password` anyone may read the
streams. The printed address is the first of this PC's addresses; for two laptops on a cable,
section 5 says which address to enter.

`check_codecs.py --grab` reads every sending channel of the running instance through
`sayguard.sources.VideoSource` and saves `<camera>_<codec>.png` plus `grid.png` (all cameras in
one image) to `<work dir>/b2_evidence` (`--out` changes it). With no instance running it starts
its own two channels, one H.264 and one H.265, and stops them afterwards. `--codec h264` grabs
only that codec; if the running instance sends none, it says which channel to switch.

## 3. Brands and URLs

The paths follow the brand presets of SayGuard's camera dialog (`sayguard/cctv.py`, part of the
CCTV integration). `generic` is the bench's own scheme, not a preset: in the dialog, enter its
full URL as a custom URL. `N` is the channel.

| `--brand` | Main stream | Sub-stream | Served |
|---|---|---|---|
| `hikvision` | `/Streaming/Channels/N01` | `/Streaming/Channels/N02` | by mediamtx directly |
| `uniview` | `/unicast/cN/s0/live` | `/unicast/cN/s1/live` | by mediamtx directly |
| `generic` | `/chN/main` | `/chN/sub` | by mediamtx directly |
| `dahua` | `/cam/realmonitor?channel=N&subtype=0` | `...&subtype=1` | through the proxy |
| `xmeye` | `/user=U&password=P&channel=N&stream=0.sdp` | `...&stream=1.sdp` | through the proxy |
| `hanwha` | `/profile1/media.smp` | `/profile2/media.smp` | through the proxy, one port per channel |
| `vivotek` | `/live.sdp` | `/live2.sdp` | through the proxy, one port per channel |

Why some brands need the proxy (checked with mediamtx v1.21.3):

- **Dahua**: mediamtx drops the query string before it matches a path, so
  `/cam/realmonitor?channel=1&subtype=1` and `?channel=2&subtype=0` would all be the one path
  `cam/realmonitor`.
- **XMEye**: mediamtx refuses the path: names "can contain only alphanumeric characters,
  underscore, dot, minus, slash", and these contain `=` and `&`.
- **Hanwha, VIVOTEK**: the preset path names no channel. Channel N listens on port + N - 1
  (8554, 8555, ...), as separate cameras would on separate addresses. In the camera dialog each
  one is a camera of its own: for cam2 enter `address:8555` and keep the channel at 1.

The proxy is part of `fake_cameras.py`: it accepts the RTSP connection, rewrites the URL of
each request to the channel's own mediamtx path and copies everything else unchanged. For XMEye
it checks the user and password in the path against `--user`/`--password` and, when they match,
logs in to mediamtx on the client's behalf. Through the proxy, streams are RTSP over TCP only
(RTP inside the RTSP connection); OpenCV and SayGuard ask for TCP first anyway. Brands served directly
offer UDP too (`--tcp-only` turns it off; `--rtp-port` moves its two UDP ports).

Other behaviour to know:

- Main and sub-stream carry the same picture: one encode is sent to both paths. `--no-main`
  publishes only the sub-stream.
- Logins use HTTP Basic authentication by default (`--auth basic`), checked by mediamtx, which
  accepts only letters, digits and `! $ ( ) * + . ; < = > [ ] ^ _ - { } @ # &` in a user name or
  password (no comma, no space); the script refuses others.
- `--auth digest` (MD5) or `--auth digest-sha256` logs readers in with RTSP Digest, as Hikvision
  and Dahua cameras do by default (section 12). The proxy checks the login itself, so every brand
  but XMEye (whose login is in its path) then goes through the proxy, and the user name and
  password may hold any character but control characters (line breaks, tabs). Each RTSP
  connection gets its own nonce, as on cameras that run live555: an answer counts only on the
  connection its challenge came on. OPTIONS needs no login; once a request on a connection has
  logged in, the rest of that connection's requests pass. mediamtx sees only the proxy, which logs
  in to it with a secret made for each run.
- A reader that connects in the middle of a GOP gets grey frames until the next key frame (at
  most two seconds; the GOP is twice the frame rate). Real cameras that do not start each
  client on a key frame look the same. FFmpeg's H.264 decoder waits for the key frame and shows
  nothing until then; its H.265 decoder shows the grey frames. SayGuard's camera dialog
  (`/api/cameras/test`) skips frames that are mostly this grey fill and shows the first whole
  one; it reads on for about 5 s (one more read timeout if the stream stalls) before it shows the least
  grey one (section 5).

## 4. Options

| Option | Default | Meaning |
|---|---|---|
| `--brand` | `hikvision` | URL scheme, see above |
| `--channels` | 4 | cameras, or NVR channels |
| `--codec` | `h264` | `h264`, `h265`, or a list cycled over the channels (`h264,h265`) |
| `--user`, `--password` | none | login readers must use |
| `--auth` | `basic` | how readers log in: `basic`, `digest` (MD5) or `digest-sha256` (section 3); the Digest ones need `--user` and `--password` |
| `--port` | 8554 | RTSP port (per-port brands: first port) |
| `--listen` | every interface | address to accept RTSP (and RTP over UDP) on; `127.0.0.1` keeps everything on this PC |
| `--tcp-only` | off | RTSP over TCP only, no UDP ports (brands through the proxy are TCP only anyway) |
| `--rtp-port` | 8000 | UDP port for RTP of the brands served directly, an even number (mediamtx wants it so); RTCP uses the next one |
| `--size`, `--fps` | `640x360`, 15 | picture size and rate (a typical sub-stream); fps 1 to 120 |
| `--bitrate` | from codec and size | kbit/s per stream |
| `--input` | see below | video file, folder, glob, `testsrc` or `webcam`; repeat for more |
| `--names` | none | labels shown after `camN`, comma-separated |
| `--mode` | `live` | `live` or `copy` (section 6) |
| `--font`, `--font-scale` | Arial on Windows, 1.0 | overlay font; 1.0 = a tenth of the frame height |
| `--encoder-h264`, `--encoder-h265` | `libx264`, `libx265` | another FFmpeg encoder |
| `--control-port` | 9980 | 127.0.0.1 port of the control and status API |
| `--status-file` | `<work dir>/fake_cameras/status.json` (`status-<control port>.json` for another control port) | status written every second |
| `--duration` | until stopped | quit after this many seconds |

Inputs: without `--input`, the channels play the recordings in the work dir in turn
(`videos/streams/cam*.mp4`, else `videos/site/*/Camera_*.mp4`, see
[VIDEO_SOURCES.md](VIDEO_SOURCES.md)), looped and scaled to `--size`; if there are none, a
synthetic test pattern (FFmpeg `testsrc2`, tinted differently per channel), so it runs on a
clean PC. `testsrc2` draws a small timer of its own at the top left, partly under the name box; for
the demo, use recordings so that the overlay clock is the only clock.

A webcam (Windows, #138): `--input webcam` streams the DirectShow camera named by the
environment variable `CAMSIM_WEBCAM`, as `ffmpeg -hide_banner -list_devices true -f dshow -i dummy`
prints it (`--input dshow:video=NAME` names it directly). It is read live, never looped, and
scaled to `--size` with the same overlay; `CAMSIM_WEBCAM_OPTS` adds FFmpeg input options such as
`-video_size 1280x720`. Channel N gets the Nth input, so put it after the video files and give one
channel more (the demo: 12 videos, then the webcam as channel 13); a setting that would leave it out
or open it on two channels, or `--mode copy`, is refused. Unplugged, its FFmpeg ends or stops
sending; either way the channel restarts with back-off (no new frame for 10 s counts as stopped)
and reopens the camera by name once it is back. The demo steps are in
[DEMO_CHECKLIST.md](DEMO_CHECKLIST.md).

Logs and the generated mediamtx config are in `<work dir>/fake_cameras/run-<control port>/`
(`--run-dir` changes it). The config holds `--password` in plain text and is deleted when the
script ends; a script that is killed leaves it. Also: `--no-main` (section 3), `--loop-seconds`
(section 6).

A number out of range stops the script at once with a message that names the option and its
range: ports 1 to 65535 (for the per-port brands, the last channel's port too), `--rtp-port` an
even number, `--fps` 1 to 120, `--channels` 1 to 64, `--size` even width and height of at least
16, `--font-scale` above 0, `--loop-seconds` above 0 and at most 3600 (in copy mode the loop at
least one frame long), `--bitrate` and `--duration` 0 or more.

Started with a GUI `pythonw.exe` (for example from a desktop shortcut you make), the script and
its mediamtx and FFmpeg processes open no console windows, and the script prints nothing, not
even why it could not start: check with `--status` that it runs (run the same command with
`python.exe` to see why it does not), and stop it with `--shutdown`. The `pythonw.exe` in the
Python installation directory and the one in a venv created by `python -m venv` are GUI programs.
In a venv created by `uv`, `pythonw.exe` is a console program in some uv versions and opens a
black console window: point the shortcut at a GUI one.

## 5. The two-laptop demo

Laptop 1 runs the fake cameras; laptop 2 runs SayGuard and adds them in the camera dialog.

```powershell
python scripts/fake_cameras.py --channels 8 --codec h265 --names "Gate,Office,Pit,Scaffold,Frame,Welding,Aisle,Dock" --user admin --password demo-pass
```

- **Overlay.** Every channel burns in its name (`camN` and the label, top left), the wall clock
  of laptop 1 to a tenth of a second (bottom left) and the frame number (bottom right), with
  text a tenth of the frame height tall on a dark box. The clock is the time the frame was
  encoded, so laptop 2 shows that clock in its picture; with both clocks in sync the
  difference is the end-to-end delay. Chinese labels need a font that has them, e.g.
  `--font C:/Windows/Fonts/msjh.ttc`.
- **Unplugging a camera.** `--stop cam3` ends that channel's publisher: readers of cam3 lose the
  stream at once, and new connections get "404 Not Found", like an NVR channel that went
  offline. `--start cam3` brings it back; its frame number starts again at 0. A cable pulled from
  a real camera would instead leave the reader waiting until its read timeout; that case is not
  simulated. `--stop all` / `--start all` act on every channel. When SayGuard gets no frame from a
  channel for `streams.offline_after_s` (10 s by default), it records one `system_camera_offline`
  event, and one `system_camera_online` about 3 s after frames come back, if they keep coming; a shorter gap records nothing. The
  gap is longer than the stop: after `--start` the channel needs a moment to publish again, and
  SayGuard's reader needs a few seconds to reconnect (it retries every second for the first 10 s,
  then backs off; those 10 s stay 10 s when `offline_after_s` is set higher). These are system
  events, not alerts (docs/INTERFACES.md section 10). After you change the cameras in SayGuard
  (the pipeline is rebuilt), the `offline_after_s` count starts again from the rebuild, so an
  outage that begins around then is recorded later.
- **Thumbnail in the camera dialog.** Since B6 (#33), an H.265 channel added in SayGuard's
  camera dialog shows a whole picture: the test waits past the grey frames (section 3). While
  face blurring is on (the default), the thumbnail is pixelated as a whole.
- **Load.** In live mode laptop 1 encodes every channel itself. If it cannot keep up, use fewer
  channels, a smaller `--size`, or `--mode copy` (no live clock).
- **Checking the network path.** Check from laptop 2: open
  `rtsp://admin:demo-pass@<laptop 1>:8554/Streaming/Channels/102` in VLC, or run
  `python scripts/check_codecs.py --grab --url <that URL>` there (one `--url` per channel); then
  `python scripts/fake_cameras.py --status` on laptop 1 shows the readers. The same check on
  laptop 1 through its own LAN address shows only that it listens on the network: that traffic
  never leaves the PC, so it passes neither the firewall nor the cable. The first time
  `fake_cameras.py` runs on laptop 1 without `--listen 127.0.0.1`, the firewall asks the
  question of section 1.
- **A direct cable.** Without a DHCP server both laptops take 169.254.x.x addresses, which the
  script does not list as this PC's addresses, and Windows treats the link as a public network.
  Give both cable adapters fixed addresses in one subnet, and allow mediamtx (and Python, for the
  brands through the proxy) on the network type Windows gives the link. Enter laptop 1's fixed cable
  address on laptop 2; it is listed in the "this PC:" line at startup. The printed stream URLs,
  `--status`, and the status file use the first address on that line, which may be Wi-Fi or a VPN.
  Turning off Wi-Fi and VPN on laptop 1 during the demo is the safest.

## 6. Low-overhead mode for measurements

Encoding on the PC that also decodes would distort a decode-load measurement. `--mode copy`
encodes each channel's loop once (`--loop-seconds`, default 20; cached in
`<work dir>/fake_cameras/cache/`) and then streams it in a loop with `-c copy`, which costs
almost no CPU. The overlay then shows the name, the frame number within the loop and
"pre-encoded loop" instead of a clock. `check_codecs.py --streams` uses this mode.

## 7. Control and status

The API listens on `127.0.0.1` only (`--control-port`, default 9980) and answers only requests
addressed to `127.0.0.1`, `localhost` or `[::1]`, so a web page cannot reach it by pointing its
own name at this PC (DNS rebinding). Open to the network are the RTSP port(s) and, for the brands served
directly without `--tcp-only`, the UDP port `--rtp-port` and the one after it; `--listen
127.0.0.1` keeps all of them on this PC. mediamtx's own API is on 127.0.0.1 too, with a login
only the running script knows.

| Request | Effect |
|---|---|
| `GET /status` | the status below as JSON (also allowed from any web page open on this PC: read-only and without passwords, but with this PC's addresses in `lan_hosts` and the URLs, the readers' user name, the ports and the process ids) |
| `GET /mediamtx/paths`, `GET /mediamtx/rtspsessions` | mediamtx's lists of paths and RTSP sessions (`check_codecs.py` reads the codecs and reader transports there) |
| `POST /channels/<id>/stop` | stop a channel |
| `POST /channels/<id>/start` | start it; optional JSON body `{"codec": "h264"}` switches its codec |
| `POST /shutdown` | stop everything and quit |

Every `POST`, and the two `/mediamtx` requests, must carry the header `X-Fake-Cameras: 1`: a
web page on another site cannot send it. The script's `--stop`, `--start`, `--status` and
`--shutdown` use this API, one of them per command; `--start` with `--codec` takes one codec.
The same status is written to the status file every second
(`--status-file`; by default `status.json`, or `status-<control port>.json` for another control
port, replaced in one step) and once more at exit with `running: false`. A script that is killed
cannot write that last one: treat a status whose `updated_unix` is more than a few seconds old
as not running.

### Status: top level

| Field | Meaning |
|---|---|
| `schema` | format version of this status, now 1 |
| `running` | false once the instance has stopped |
| `updated`, `updated_unix` | when this status was made (local ISO time, Unix seconds) |
| `started` | when the instance started |
| `brand` | `--brand` |
| `mode` | `live` or `copy` |
| `host` | this PC's address used in the URLs (first of `lan_hosts`, else 127.0.0.1) |
| `listen` | the `--listen` address when the instance accepts on that one only, else null |
| `lan_hosts` | this PC's IPv4 addresses that other PCs may use; with `--listen` (other than `0.0.0.0`) only that address, which for `127.0.0.1` no other PC can reach |
| `rtsp_ports` | RTSP ports in use |
| `transports` | `["udp", "tcp"]` or `["tcp"]` |
| `auth` | true if readers must log in |
| `control_port` | port of this API |
| `mediamtx` | `version`, `api_port` (127.0.0.1 only), `pid` |
| `channels` | one entry per channel, below |

### Status: each channel

| Field | Meaning |
|---|---|
| `id` | `cam1`, `cam2`, ... (what `--stop` / `--start` take) |
| `channel` | channel number N in the URL |
| `name` | text burned into the picture |
| `codec` | `h264` or `h265` |
| `size`, `fps_target` | picture size and nominal frame rate |
| `state` | `starting`, `sending`, `stopped`, or `restarting` (FFmpeg exited; retried after a growing pause) |
| `sending` | true when FFmpeg runs and mediamtx has the stream |
| `readers` | RTSP clients reading this channel now (main plus sub-stream) |
| `frames_sent` | frames sent by the current FFmpeg run; in live mode about the number in the picture (that one starts at 0, and this count is updated once a second) (in copy mode the picture shows the frame's place in the loop) |
| `frames_total` | frames sent since the instance started, over every run |
| `fps` | send rate reported by FFmpeg |
| `bitrate_kbps` | sub-stream bit rate arriving at mediamtx over the last second |
| `port` | RTSP port of this channel |
| `url_main`, `url_sub` | URLs for other PCs, without login (an XMEye password shows as `***`) |
| `user` | user name readers log in with, or null |
| `restarts` | times FFmpeg had to be restarted |
| `since` | when the current FFmpeg run started |
| `last_error` | last FFmpeg failure, or null |
| `pid` | FFmpeg process id, or null |

## 8. check_codecs.py

| Command | What it does |
|---|---|
| `python scripts/check_codecs.py` | OpenCV and FFmpeg versions; licence of OpenCV's bundled FFmpeg; decodes a short H.264 and H.265 sample with OpenCV; how `sayguard.sources` opens streams and over which transport. Exit code 1 if the licence is not LGPL or a sample fails to decode |
| `... --grab [--user U --password P]` | one PNG per channel (section 2), with the codec mediamtx reports and the RTSP transport of each reader |
| `... --grab --url URL [--url URL ...]` | one PNG per URL (`url1.png`, `url2.png`, ...; `grid.png` too when two or more gave a frame), e.g. from another PC. The codec shows as `?`, the mediamtx codec stays blank and the transport `-`: only the fake cameras' own control API (127.0.0.1) reports those |
| `... --codec h265 --streams 8 --seconds 60` | decode load (below); `--streams 4,8,12,16` and `--hwaccel none,any` give one row per combination |

The licence check reads `cv2.getBuildInformation()` (Video I/O section: any x264, x265 or GPL)
and scans the FFmpeg library bundled with opencv-python (`opencv_videoio_ffmpeg*.dll` on
Windows, `opencv_*.libs/libav*` on Linux) for the licence string FFmpeg compiles in and for
`--enable-gpl`, `--enable-nonfree`, `libx264` and `libx265`.

**Decode load.** The script starts its own fake cameras in copy mode (`--mode live` to encode
instead), Hikvision URLs, sub-stream only, and reads N streams only through
`sayguard.sources.VideoSource`, as the pipeline does. After `--warmup` seconds it measures for
`--seconds`:

- reader CPU: CPU time of the check_codecs process (all its threads, psutil) per second of the
  window, as a share of one core and of all logical cores; the fake cameras run in other
  processes. "Whole PC CPU" is the machine's total, for context;
- decoded fps per stream, and dropped frames: frames the fake cameras sent in the window
  (`frames_total`) minus frames VideoSource decoded, overall and for the worst stream. FFmpeg
  reports the frames it sent once a second, so a difference of up to a second's worth of
  frames per stream is the resolution of this figure, not a loss;
- outages: streams that went offline during the window;
- RTSP transport of the readers as mediamtx reports it.

It prints the PC (CPU, cores, RAM, OS, Python, OpenCV) and a markdown table (Python 3.11 names
Windows 11 `Windows-10-10.0.<build>`: a build of 22000 or more is Windows 11); `--json` also
saves the rows. The command can be rerun as is: the inputs are fixed and the loop clips are
cached; the numbers vary a little from run to run.
Measured numbers stay out of the docs; any number quoted in them goes through
[FACTS.md](FACTS.md).

`--hwaccel` asks OpenCV for hardware decoding (`CAP_PROP_HW_ACCELERATION`) in the streams
VideoSource opens, by wrapping its open parameters for the run; `sayguard/sources.py` is not
changed. The table shows what was asked and what OpenCV reports it used.

Each row is measured in a reader process of its own. If the hardware decoder crashes that
process, the row says so ("reader process crashed"; "reader process hung" when it has not
finished `--seconds` + `--warmup` + 120 s after it started) and the other rows are measured as
usual; `--json` rewrites its file after every row. What a reader process prints (streams without
a frame, decoder messages) is shown on stderr once its row is done; the table goes to stdout.

`--streams` measures one codec per run, and `--json` is not written by `--grab`: both are option
errors (exit code 2) rather than being ignored. The fake cameras of `--streams` run with
`--tcp-only`, so its transport column cannot show which transport OpenCV picks by itself; for
that, `--grab` an instance started without `--tcp-only`.

Without an FFmpeg command line no H.264/H.265 sample can be made: the report then prints
`NOT verified` for those decoders, and only the licence counts for the exit code. An `--ffmpeg`
that does not exist or cannot run is an error (exit code 2).

A number out of range is an option error (exit code 2) that names the option. The times
`--seconds`, `--warmup`, `--settle` and `--timeout` are at most 86400 s (one day).

## 9. Findings

Checked on the development PC (Windows 11, opencv-python-headless 5.0.0.93, mediamtx v1.21.3).
The licence result is for that headless wheel; the `opencv-python` wheel of `requirements.txt`
and the installer was not checked here: run `check_codecs.py` with it before release.
That PC has no recordings, so the fake cameras played the synthetic test pattern; the line
above the `--streams` table and its `--json` file name the input.

- **Licence: LGPL.** The FFmpeg bundled in opencv-python
  (`opencv_videoio_ffmpeg500_64.dll`) carries FFmpeg's licence string "LGPL version 2.1 or
  later" and contains none of `--enable-gpl`, `--enable-nonfree`, `libx264` or `libx265`; the
  Video I/O section of the build information names no x264, x265 or GPL. A unit test
  (`tests/test_check_codecs.py`) repeats the check wherever the tests run, on CI against the
  Linux wheel: it fails if a GPL build turns up, and also if an opencv-python wheel is installed
  but its FFmpeg library is not found; it is skipped only where no such wheel is installed.
- **H.265 decodes.** OpenCV decodes H.265 and H.264, from files and from the fake cameras'
  RTSP streams.
- **RTSP over TCP.** With `OPENCV_FFMPEG_CAPTURE_OPTIONS` unset, OpenCV asks FFmpeg for RTSP
  over TCP first, and mediamtx reports every VideoSource reader of the fake cameras as TCP. A
  server that refuses TCP gets UDP instead (seen with a mediamtx that allowed UDP only). Setting that variable replaces
  OpenCV's options, so it must then include `rtsp_transport;tcp`; `check_codecs.py` warns
  otherwise.
- **Software decoding, and hardware decoding does not help.** OpenCV decodes in software unless
  asked otherwise (`CAP_PROP_HW_ACCELERATION` reads back NONE), and SayGuard does not ask, so
  it decodes in software today; every software row of the load measurement decoded all streams
  at full rate. With `CAP_PROP_HW_ACCELERATION` = ANY, OpenCV picked D3D11 on this PC, but the
  H.265 RTSP streams delivered almost no frames: the hardware decoder reported errors
  ("Failed to execute: 0x80070057"), OpenCV's read failed and VideoSource kept reconnecting.
  With more streams the reader process crashed (access violation). A single stream on its own
  varied between runs: it once decoded every frame and, on the same day, none. From a file, an H.265 clip
  decoded with D3D11 and an H.264 clip did not. A likely part of the cause, not proven, is that
  a reader joins in the middle of a GOP, which the software decoder survives (grey frames until
  the next key frame). Keep software decoding; revisiting hardware decoding would start with
  VideoSource reading from a key frame.
- **Opening many streams is slow at start.** OpenCV opens FFmpeg captures one at a time per
  process (see `sayguard/sources.py`), so with eight streams the last one shows its first
  frame several seconds after the first one.
- **Decode load.** The CPU and dropped-frame figures for 4, 8, 12 and 16 H.265 sub-streams are
  not kept here: they depend on the PC, and measured numbers stay out of the docs. Run the
  command of section 8 on the PC in question; it prints the PC's specs with the table.

## 10. For the installer

SayGuard needs an `ffmpeg.exe` of its own: `sayguard/asr.py` decodes the browser's audio with it.
`asr.py` runs plain `ffmpeg`, so the installer must put the LGPL build on the `PATH` of the
SayGuard service (on a development PC, the `ffmpeg` on `PATH` may be the GPL bench build).
Ship an **LGPL** build, for example a BtbN `win64-lgpl-8.1` zip
([releases](https://github.com/BtbN/FFmpeg-Builds/releases)), with its licence text and the
pointer to its source code. Take it from a dated release (`autobuild-YYYY-MM-DD-HH-MM`, files
named like `ffmpeg-n8.1.3-35-g<commit>-win64-lgpl-8.1.zip`), not from `latest`, which floats.
BtbN keeps only the last 14 daily builds (and the last build of each month for two years), so
keep the zip itself, its release name and the FFmpeg commit in its file name with the installer's
build files instead of relying on that page. LGPL builds lack the x264 and x265 encoders (those are GPL), but
they decode H.264, H.265 and the browser audio formats (WebM/Opus, Ogg, MP4/AAC, WAV) with
FFmpeg's own decoders. That build was not tested here; check `sayguard/asr.py` with it before
release. Video decoding needs no separate FFmpeg: it uses the LGPL FFmpeg inside opencv-python.

## 11. Known limits

- Main and sub-stream are the same picture.
- Brands through the proxy are TCP only, and so is every brand with `--auth digest`. The Digest login
  offers no `qop` and never says `stale`, and once a request of a connection has logged in, the
  connection's later requests are not checked again; real cameras may differ there (section 12).
- The proxy takes at most 512 connections at once. The per-address limit counts only connections
  that have not sent a request yet (at most 16 from one address); a connection that has sent one,
  an OPTIONS is enough, no longer counts against it. Every request must be complete within 10 s
  of its start (the first one within 10 s of connecting); between requests there is no limit,
  since a playing reader may stay quiet. A reader that takes no data for 30 s is dropped. So a
  single host on the network that opens connections and sends one request on each can take all
  512 places: run the demo on a network of its own (the two laptops on one cable).
- `--stop` ends the stream at once; a cable that silently stops delivering is not simulated.
- Video only, no audio track.
- If mediamtx exits, the script stops every channel and ends (exit code 2, with mediamtx's log);
  it does not restart mediamtx. In the demo, run the same command again.
- Only the TCP ports are checked before start. If the UDP port `--rtp-port` (or the one after it)
  is taken, mediamtx itself refuses to start and its own bind error is shown.
- Tested with mediamtx v1.21.3. Another version may reject the generated config; its error is
  shown at start (the log is in the run folder).

## 12. Brand compatibility

SayGuard's camera dialog (`sayguard/cctv.py`) has a preset per brand. The demo uses no real
camera or NVR, so the Hikvision and Dahua presets were checked against the vendors' own
documents and then tested with these fake cameras (#38, November 2026); no preset was tested on a
real camera or NVR. The other brands keep the presets they had and were not checked.

| Brand | Sub-stream of channel N (preset) | NVR channels | RTSP login (vendor default) | Status | Official documents |
|---|---|---|---|---|---|
| Hikvision | `/Streaming/Channels/N02` | `N02` is the stream ID: channel x 100 + stream type (1 main, 2 sub, 3 third). On a recorder with analog inputs the IP channels come after the last analog one (16 analog: IP 17-32); the NVR listing asks channels 1-32 | Digest, MD5 by default; SHA256 and MD5/SHA256 can be chosen, and a digest/basic mode. **Keep MD5**: SayGuard reads the video with the FFmpeg inside OpenCV, which cannot answer SHA-256 Digest | Checked against the official documents and tested with the simulator; not tested on a real device | [RTSP URL example](https://supportusa.hikvision.com/support/solutions/articles/17000129022-do-you-have-an-example-showing-the-format-for-getting-a-rtsp-stream-from-a-camera-), [URL format (NVR/DVR/IPC)](https://supportusa.hikvision.com/support/solutions/articles/17000129064-how-do-i-get-my-rtsp-stream-), [ISAPI: stream ID and channel numbers](http://enpinfo.hikvision.com/unzip/20201110210551_77443_doc/GUID-515FF2B5-5E01-4F03-8B81-4CA5BD621965.html), [Network Security Hardening Guide, 2.15 and 2.28](http://pro-av.hikvision.com/content/dam/hikvision/eu/support/cybersecurity/Network-Security-Hardening-Guide-new-1.pdf), [NVR/DVR communication matrix (RTSP 554, MD5)](https://assets.hikvision.com/prd/public/all/doc/m000007984/Hikvision-NVR-and-DVR-Product_Communication-Matrix_Baseline_20200429.pdf) |
| Dahua | `/cam/realmonitor?channel=N&subtype=1` | `channel` starts at 1; on an NVR it is the camera's channel on that NVR. `subtype` 0 is the main stream, 1 the sub-stream | Digest by default; Basic or None can be chosen | Checked against the official documents and tested with the simulator; not tested on a real device | [Network Camera Web 3.0 Operation Manual V2.0.1, 4.6.2](https://www.dahuasecurity.com/asset/upload/uploads/soft/20191107/5-Dahua-Network-Camera-Web-3.0-Operation-Manual_V2.0.1.pdf), [Speed Dome Web3.0 Operation Manual V1.0.0, 4.6.3.1](https://www.dahuasecurity.com/asset/upload/product/20180523/Dahua-Network-Speed-Dome-Web3_0-Operation-Manual-V1_0_0-201805226.pdf), [Villa VTO User's Manual V1.0.1, table 7-13 (NVR channel)](https://www.dahuasecurity.com/asset/upload/product/20180524/Villa-VTO-(Version-3_1)_Users-Manual_V1_01.pdf), [password rules](https://www.dahuasecurity.com/about-dahua/news-events/notice/initialization-and-password-reset-for-networking-cameras-v1) |
| Uniview | `/unicast/cN/s1/live` | channel N | not checked | Not checked | |
| Hanwha | `/profile2/media.smp` | channel 1 only (use a custom URL for an NVR); which profile is the sub-stream is not verified | not checked | Not checked | |
| VIVOTEK | `/live2.sdp` | channel 1 only (use a custom URL for an NVR) | not checked | Not checked | |
| XMEye / generic | `/user=U&password=P&channel=N&stream=1.sdp` | channel N | user and password in the path | Not checked | |

What the documents also say, for Hikvision and Dahua:

- **Port** 554 for both (Hikvision's communication matrix, Dahua's manual). One Hikvision support
  page gives 10554 in its example; if 554 does not answer, use the RTSP port set on the device.
- **Path spelling.** Hikvision's documents write both `/Streaming/Channels/` and
  `/Streaming/channels/`; the preset uses the first, as in Hikvision's RTSP example.
- **Passwords.** Dahua allows special characters except `' " ; : &`; Hikvision allows special
  characters and lists no exception. The dialog percent-encodes every character of the user name and
  password, and FFmpeg decodes them again before it logs in (tested below).
- **Account lock.** Hikvision blocks the client's IP address after 7 failed logins, for 30 minutes,
  by default. Dahua locks an account after failed logins by default; one Dahua manual (Security Radar
  V1.0.3) says 5 failures, 5 minutes. A dialog test with a wrong password usually costs one failed
  login (up to three when the camera closes the connection after its challenge), an NVR listing one.
- The documents do not say which Digest variant (`qop`, `stale`, nonce lifetime) the cameras use,
  nor how they treat a request without a login after the first one. The simulator's choices
  (section 3) are assumptions.

How it was tested, with OpenCV 5.0.0 (its FFmpeg's libavformat is 61.7.100): by the tests in
`tests/test_camera_brands.py` (the end-to-end ones need mediamtx and FFmpeg and are skipped on CI),
which call the dialog's test and the NVR listing below the web page, and once through the dashboard
itself in a headless browser (#38), which also added the cameras. The fake cameras ran like this
(the dashboard run had 4 channels of each brand, on ports of its own):

```powershell
python scripts/fake_cameras.py --brand hikvision --auth digest --user admin --password 'Hk:p@ss/w#rd%&?9' --codec h264,h265 --channels 2
python scripts/fake_cameras.py --brand dahua --auth digest --user admin --password 'Dh@/#%?!=+,(1)' --codec h264,h265 --channels 2
```

- The dialog's test (`/api/cameras/test`) shows a whole picture of the H.264 and the H.265
  sub-stream, and names a wrong password, for both brands with passwords like these (the tests add
  a `"` to the Hikvision one; PowerShell 5.1 drops a `"` inside an argument, so it is left out here).
  In the dashboard run, the "Add camera" dialog added one camera of each brand this way.
- The NVR listing checks the login once, then lists the channels; a wrong password stops it before
  any channel is asked. In the dashboard run, ticked channels of both brands were added with it.
- SayGuard's reader logs in again and gets frames after the fake cameras are stopped and started
  again on the same port, as after a camera or NVR restart (the tests, and the dashboard run, where
  the stopped cameras showed offline and came back by themselves).
- With `--auth digest-sha256`, SayGuard's own check logs in but FFmpeg is refused (401), so the
  dialog says no picture came; hence "keep MD5" in the table.

## 13. ONVIF discovery (B15)

The camera dialog's "Find ONVIF cameras" sends one WS-Discovery Probe on the LAN and lists the
devices that answer, each with its likely brand; "Use" fills in that brand's preset with the
device's IP address. With the user name and password, "Get the ONVIF sub-stream" asks the picked
device (ONVIF GetProfiles and GetStreamUri) for its lowest-resolution stream and fills it in as a
custom URL. The requests and their limits are in `docs/INTERFACES.md`, section 3.

- **An extra, not the main way in.** Hikvision turns ONVIF off by default from firmware v5.5.0,
  and many cameras ship with it off; when nothing answers, the dialog says so and leads back to the
  brand presets above.
- **Not tested on a real ONVIF camera** (none is available). The tests in
  `tests/test_camera_onvif.py` use a fake WS-Discovery responder and a fake ONVIF device on
  127.0.0.1 (WS-Security digest and HTTP Digest logins); one of them plays the stream the fake
  device names from these fake cameras (needs mediamtx and FFmpeg; skipped on CI).
- **Neither these fake cameras nor camsim answer ONVIF.** To show the feature without a camera, run
  a fake ONVIF camera on the SayGuard PC, next to a fake Hikvision camera on port 8554, and start
  SayGuard with `SAYGUARD_ONVIF_PROBE_TARGET=127.0.0.1:37020`, so the Probe goes to it and not onto
  the network:

  ```powershell
  python scripts/fake_cameras.py --brand hikvision --channels 1 --listen 127.0.0.1 --user admin --password demo-pass
  python -m tests.test_camera_onvif --probe-port 37020 --rtsp rtsp://127.0.0.1:8554 --user admin --password demo-pass
  ```

  In the dialog: "Find ONVIF cameras", "Use", the user name and password, **"Get the ONVIF
  sub-stream"**, then "Test connection" and add. "Use" alone fills in the Hikvision preset on port
  554, where this fake camera does not listen (it uses 8554), so its test says the address cannot
  be reached; the ONVIF sub-stream carries the right port.
- **The installed service** takes its environment from `installer/sayguard-service.xml`, not
  from the shell, so `SAYGUARD_ONVIF_PROBE_TARGET` set in a terminal does not reach it. Without
  the variable the Probe goes to the multicast group and the fake on 127.0.0.1 never sees it.
  Showing the fake through the service needs the variable in the service's environment; this has
  not been set up or tried.
- **Account lock.** A wrong password costs one failed login per "Get the ONVIF sub-stream": the
  password is tried once and nothing more is asked.
