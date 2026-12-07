English | [繁體中文](INTERFACES.zh-TW.md)

# Interfaces between the work packages

The three work packages each build their own part of SayGuard:

- **A**: the chip and the models.
- **B**: cameras and the dashboard.
- **C**: the installer, the Windows service and the two demo laptops.

This page is what they promise each other. Code follows this page.

**To change something here, tell lead first** (`python tools/team.py say "…" --to lead --issue <N>`). Lead updates this page, and the code changes after that.

**Where this page and a task's own text disagree, this page wins.** Every place where it deliberately replaces a task's text says "replaces".

`OWNERS` lists who owns which files.

A task code in brackets, such as (B4), names the task that builds that part. Anything without one is how the code already works once PR #9 and this PR are merged.

PR #9 brings the UGen300 backend, `sayguard/chiplock.py`, `tools/chip.py`, `docs/UGEN300.md` and `detector_state` in `/api/state`. Merge PR #9 before this page.

This PR itself adds:

- `sayguard/runtime.py` (section 4);
- `sayguard/state.py` (section 7);
- `sayguard/codes.py` (section 6).

**`sayguard/__main__.py`** belongs to c1 and lead.

- C2 does the service side: `uvicorn.Server`, put on `app.state.server`, and exit code 3 (sections 1 and 5).
- B5 (#32) wired in `bind_host` with `--host auto`, `proxy_headers=False`, `serve.lock` (section 2, Start-up step 1) and the `reset-pin` subcommand (sections 4 and 5).
- Lead wires in each new piece as soon as it lands:
  - the command-line overrides, right after PR #9 and this PR merge;
  - `load_and_build` and its fallback (section 2, Start-up steps 2 to 4), after B4.

1. [Platform, install paths and ports](#1-platform-install-paths-and-ports)
2. [Configuration: the base YAML and local.yaml](#2-configuration-the-base-yaml-and-localyaml)
3. [Cameras, stored secrets and rebuilding the pipeline](#3-cameras-stored-secrets-and-rebuilding-the-pipeline)
4. [HTTP API: routers, login and API keys](#4-http-api-routers-login-and-api-keys)
5. [LAN access: lan.enabled](#5-lan-access-lanenabled)
6. [Status codes](#6-status-codes)
7. [What /api/state holds](#7-what-apistate-holds)
8. [ChipSession](#8-chipsession)
9. [Model backends](#9-model-backends)
10. [Events: kind, system events and subscribe](#10-events-kind-system-events-and-subscribe)
11. [Webhook payload](#11-webhook-payload)
12. [Dashboard scripts](#12-dashboard-scripts)

## 1. Platform, install paths and ports

**Windows 11, 64-bit only.** ASUS publishes the UGen300 driver for Windows 11 only.

Unit tests also run on Linux in CI, so code that calls Windows APIs needs a fallback or a skip in tests.

| What | Where | Notes |
|---|---|---|
| Program | `%ProgramFiles%\SayGuard\` | Read-only while running. Holds the bundled Python, `sayguard\`, `web\`, `configs\product.yaml` and the service wrapper (C5, C2). |
| Data (`SAYGUARD_WORK`) | `%ProgramData%\SayGuard\` | Everything that changes. An upgrade keeps it. Uninstalling asks the owner whether to keep it, and deletes it by default (C9). |
| Settings and records | `…\SayGuard\state-product\` | The product's state folder (section 2): `local.yaml`, `rules.json`, `events.db`, `snapshots\`, the PIN and session files (B5) and the webhook outbox (C6). |
| Models | `…\SayGuard\models\` | Our own HEFs and weights, put there by the installer (C5). Hailo GenAI HEFs (`genai\Qwen2.5-1.5B-Instruct.hef`, `genai\Whisper-Small.hef`) are not in the installer: C10's provision script copies them from the USB stick after checking their SHA-256. While one is missing SayGuard runs and the status page names the file (C5). |
| Logs | `…\SayGuard\logs\` | The service log, rotated (C2), and the installer log (C7). |
| Chip lock | `…\SayGuard\chip.lock` | `SAYGUARD_CHIP_LOCK` points here. |

- Configs name data files as `@work/…`, which `sayguard.config.resolve` turns into a path under `SAYGUARD_WORK`. They never use absolute paths.
- On a development PC, `SAYGUARD_WORK` defaults to `D:/ugen-work`.

**Who can open the data folder (C5)**

The installer:

- makes Administrators the owner of the whole `%ProgramData%\SayGuard\` tree (`icacls … /setowner *S-1-5-32-544 /T`);
- replaces its permissions with full control for SYSTEM and Administrators only;
- turns off inheritance from `%ProgramData%`.

**It keeps an existing folder only if every part of it already looks like that.** By default any user can create folders under `%ProgramData%`, so someone could create `SayGuard\` before the install and plant files the service would later trust: a `local.yaml`, an API key hash, a weights file.

- **What it checks.** On every install and upgrade, before touching an existing `%ProgramData%\SayGuard\`, the installer walks the whole tree. It keeps the folder only if every folder and file is owned by Administrators or SYSTEM and no other account can write to any of them.
  - A folder SayGuard left behind (an upgrade, or data kept at uninstall, C9) passes this check.
  - A folder someone else made does not.
- **If the check fails,** the installer renames the folder to `SayGuard.untrusted-<time>` and starts with an empty one.
  - If the rename fails (a file in it is held open), the installer stops with a message. It never goes on with that folder.
- **Creating a new folder.** Until its permissions are replaced, a new folder inherits "any user can add files" from `%ProgramData%`. So the installer:
  1. creates it with a call that fails if `SayGuard\` already exists. Reusing an existing folder, as Inno Setup's `[Dirs]` does, is not enough. If the folder has reappeared since the rename, or the create fails for any other reason, the installer stops with a message;
  2. then does the three steps above;
  3. then checks that the folder is still empty. If anything is in it, the installer renames it aside as above and stops;
  4. only then copies models or anything else in.

The tree needs this protection for three reasons:

- The state folder holds the camera passwords and the PIN hash. Reading the file is all it takes to decrypt the passwords (section 3).
- The LocalSystem service loads files from `models\`, and some weight formats run code when they are loaded.
- Anyone who can write `chip.lock` can keep the chip from SayGuard.

So a manual run on the product machine is done from an administrator prompt.

**Service (C2)**

This table replaces the draft WinSW file in PR #5.

| | |
|---|---|
| Name | `sayguard` (display name "SayGuard") |
| Account | LocalSystem, delayed automatic start. The service SID type is `unrestricted` (`sc sidtype sayguard unrestricted`), which the firewall rule below needs. |
| Dependency | **None.** This replaces the `depend` line in C2. If SayGuard depended on the Hailo USB service and that service were missing, Windows would refuse to start SayGuard, and the status page could never say "driver missing". The delayed start gives the Hailo USB service time to come up. After that, SayGuard reports `loading` or `no_driver` and keeps retrying. |
| Command | `python -m sayguard serve --config "%ProgramFiles%\SayGuard\configs\product.yaml" --host auto --port 8000` |
| Environment | `SAYGUARD_WORK=%ProgramData%\SayGuard`, `SAYGUARD_CHIP_LOCK=%ProgramData%\SayGuard\chip.lock`, `SAYGUARD_SERVICE=1` |
| Restart | On any failure: after 5 s, 5 s, 30 s, then every 60 s. The count resets after 1 hour without a failure. The log rotates, so a restart loop cannot fill the disk. A requested restart is exit code 3, and the wrapper counts it as a failure too (section 5). |
| Stop | `stoptimeout` 90 s. When idle, a stop takes a few seconds; C2's test expects under 10 s. The margin is for a chip run or a language-model reply still in progress, which must finish before the chip is released. Killing the process makes the device reset. |

`serve` starts uvicorn with `proxy_headers=False` (B5). That way the request's client address is always the real TCP peer (section 4).

**Ports**

| Port | Who | Listens on |
|---|---|---|
| 8000 | SayGuard: dashboard and API | 127.0.0.1, or every interface when LAN access is on (section 5) |
| 11434 | hailo-ollama or Ollama, only if D4 runs the language model as a separate server | **127.0.0.1 only.** By default hailo-ollama listens on port 8000 on every interface, which clashes with SayGuard and exposes it. Start it with `OLLAMA_HOST=127.0.0.1:11434` (A8, C7). |
| 8001 | A second SayGuard on the same development PC, for the multi-host demo (B14) | 127.0.0.1 only (see below) |
| 8554 | Laptop 1's simulated cameras (RTSP, the mediamtx default; B2, C16) | Laptop 1's LAN address |

**The second instance on port 8001 (B14)** is for a development PC that has the PC backends (PyTorch) installed. The installed product carries no PyTorch.

- It uses its own config, so it has its own state folder, settings, records and PIN (section 2).
- It keeps the same `SAYGUARD_WORK` and `SAYGUARD_CHIP_LOCK` as the first instance. Models are shared, and both instances see the same chip lock.
- Only one process can open the chip, so it runs the PC backends. It shows the first instance as the chip's holder and does not compete for the chip.
- It listens on 127.0.0.1 only, and the first instance reaches it as a peer at `http://127.0.0.1:8001`.

**Firewall (C5, C9)**

The installer adds one inbound rule:

- for the `sayguard` service only (`-Service sayguard`), so no other program can use it;
- local port TCP 8000;
- remote addresses `LocalSubnet`;
- profiles Private and Domain.

This rule depends on two things:

- **The service SID type** (above). Windows applies a service-scoped rule only to a service whose SID type is `unrestricted` or `restricted`.
- **The Python child process.** C5 checks on laptop 2 that the rule also covers the Python process the service wrapper starts. If it does not, C5 tells lead before choosing another way.

Further rules:

- This is a new duty for C5.
- Uninstalling always removes the rule (C9). This replaces C9's "if LAN access was on".
- SayGuard itself never changes the firewall.
- Windows 11 treats a newly joined network as Public, and on a Public network the rule does not apply. While LAN access is on, `/api/state` reports this (section 7), and the status page tells the owner to set the network to Private.

**Environment variables**

| Variable | Meaning |
|---|---|
| `SAYGUARD_WORK` | The data folder. Default: `D:/ugen-work`. |
| `SAYGUARD_CHIP_LOCK` | The chip lock file. Default: `<SAYGUARD_WORK>/chip.lock`. |
| `SAYGUARD_USER` | Who is using the chip, as `tools/chip.py` shows it. For shared development machines. |
| `SAYGUARD_CHIP_HELD` | `tools/chip.py` sets it for the command it runs. Never set it by hand. |
| `SAYGUARD_SERVICE` | (C2) `1` when the service wrapper started SayGuard. A requested restart then ends the process (section 5). |
| `SAYGUARD_TEST_SECRETS` | (B4) `1` lets tests store secrets without DPAPI (section 3). For tests only. |

## 2. Configuration: the base YAML and local.yaml

**The base config** ships with the program and is never edited while running:

- `configs/product.yaml` in the installer (C5);
- `configs/site.yaml` and the others during development.

**local.yaml (B4).** Whatever the owner changes in the dashboard is saved in a separate file, `local.yaml`. It is never written into the base config.

**Only configs that ask for it save settings.** A base config asks with this key:

```yaml
local_file: "@work/state-product/local.yaml"
```

This replaces #19's rule that `SAYGUARD_WORK/state/local.yaml` is always merged.

**A config without `local_file`**

- It has no saved settings. `update_local` raises `sayguard.config.SettingsOff`, and an exception handler in `create_app` (B4) turns that into 409 with code `settings_off`. So every key in the table below answers the same way, whichever package writes it.
- **It has no login either.** It cannot store a PIN, so local requests may do everything that would otherwise need a session, as today. The `/api/auth` endpoints answer 409 `settings_off` to a local request; from the LAN, 403 `lan_off` comes first (section 4).
- **It is never reachable from the LAN,** because serve binds no LAN address while no PIN is set (section 5).
- **The dashboard never opens the wizard by itself there.** The wizard's steps would all answer 409, and its progress (`setup`) cannot be saved.
  - B4 adds `saves_settings: false` to `/api/config` for such a config, and B8 reads it.
  - For these configs, this replaces B8's "opens by itself while there is no PIN or no camera".
- **What keeps working.** Rules are records in `rules_file`, not settings, so they keep working.
  - So the evaluation configs (`configs/eval/*.yaml`), the Stage I demos (`configs/site.yaml`, `configs/warehouse.yaml`) and `serve` with the default config stay usable, including in A8's and A9's acceptance runs.
  - They never pick up the owner's settings.
- **To try saved settings, login or a pipeline rebuild during development,** use a config that sets `local_file`.
  - B4 adds `configs/dev_local.yaml` (`configs/site.yaml` plus `local_file`) for its own tests.
  - A5's acceptance #3 and B5's login tests use it too. This replaces A5's `configs/site.yaml`.

**One state folder per config.** A config that sets `local_file` keeps all of its records in the folder that holds `local.yaml`, named `@work/state-<config file name without .yaml>/`:

- `rules_file`, `events_db` and `snapshots_dir`;
- the PIN and session files (B5; this replaces #32's `SAYGUARD_WORK/state/`);
- the webhook outbox (C6).

| Config | State folder |
|---|---|
| `configs/product.yaml` (C5) | `@work/state-product/` |
| b1's `configs/demo_*.yaml` run configs, for example `configs/demo_wizard.yaml` | `@work/state-demo_wizard/` |
| `configs/dev_local.yaml` (B4) | `@work/state-dev_local/` |
| The 8001 instance's config (B14) | `@work/state-<its name>/` |

- So one config's rules, events and PIN never show up in another. The Stage I configs keep their folders (`@work/state/`, `@work/state_site/`), which no `local_file` config uses.
- Resetting the wizard means clearing that config's state folder. This replaces B8's "clear `SAYGUARD_WORK/state`".

**The setup wizard's progress (B8).** `setup` in `local.yaml` holds it. `sayguard/wizard.py` reads and writes it through `GET` and `PUT /api/setup`:

```yaml
setup:
  step: rules        # pin | cameras | mode | rules | alarm: where the wizard opens again
  mode: helmet       # helmet | warehouse: the safety mode chosen in the wizard (recorded only, see below)
  done: true         # set by the wizard's "Finish"
```

- **The dashboard opens the wizard by itself** while the config saves settings, `done` is not `true`, and there is no PIN or no camera yet (`wizard.wants_wizard`). A damaged PIN file counts as a PIN that is set. It opens at the saved `step`, after the PIN step when the browser is not logged in.
- **A wizard closed half-way** after the PIN and a camera were set does not cover the dashboard at every load (a guard's screen). The ⚡ button opens it at the saved `step`, and the dashboard marks that button while `done` is not `true` and a step past `pin` is saved.
- Once `done` is `true` it never opens by itself again; the ⚡ button still opens it, at the first step.
- **`GET /api/setup`** answers `{saves_settings, has_pin, cameras, step, mode, done, open}`; `open` is that decision. On a config without `local_file`: `saves_settings` and `open` are `false`.
- **`PUT /api/setup`** `{step?, mode?, done?}` saves what it is sent (`null` counts as not sent) and keeps the format's other keys, then answers as `GET`; anything else under `setup` is dropped. Any other key or value answers 422, also a `done` that is not a JSON `true` or `false` (`"yes"`, `1`); a config without `local_file` answers 409 `settings_off`; like every write it needs a session or a `write` key (section 4).
- **A hand-edited value that does not follow the format** reads as not saved: step `pin`, no mode, not done. Only `done: true` is done. The next `PUT` drops such a value instead of writing it back.
- **The mode is recorded only.** Warehouse mode needs a floor plan that the installer calibrates in the config file (`site:`), so choosing it in the wizard never changes the running pipeline; the wizard says so.
- The wizard's other steps save through what exists: the PIN through `/api/auth` (B5), cameras through `/api/cameras` (B4, B6), rules through `/api/rules`. Its alarm-sound switch is B3's mute, which each browser keeps; B8 writes no `alarm` key.

**Reading the configuration**

`sayguard.config.load_config(path)` reads the base file. If the base config sets `local_file` and that file exists, it merges the file over the base:

- Mappings merge key by key, at every depth.
- A list or a plain value in `local.yaml` replaces the base value whole. For example, `cameras: []` means no cameras.
- When the base config has a `site:` block (warehouse mode, for example `configs/warehouse.yaml`), `load_config` ignores `cameras` and `camera_next` from `local.yaml`. The calibrated cameras come from the config file only.

These helpers sit next to it in `sayguard/config.py` (B4):

```python
from sayguard.config import read_local, update_local, effective, apply_overrides, load_and_build

read_local(cfg) -> dict                  # the saved settings only; {} when there are none
update_local(cfg, lambda d: d.setdefault("notify", {}).update(outputs=outputs))   # SettingsOff without local_file
effective(cfg) -> dict                   # the base config merged with the current local.yaml
apply_overrides(cfg, {"detector.backend": "hailo"})       # dotted keys -> nested keys
load_and_build(config_path, overrides, use_local=True) -> (cfg, pipe)   # raises if the build fails
```

- **`effective(cfg)`** is for settings that change without a rebuild: `shifts`, `notify`, `alarm` and `lan`. API keys (`auth.api_keys`) are read from `local.yaml` only, never merged with the base config (section 4). `effective(cfg)` reads `local.yaml` again on every call, so a shift saved through `update_local` reaches C6's routing at once. `rt.cfg` is only what the pipeline was built from.
- **`apply_overrides`** turns the command-line overrides (dotted keys, for example from `serve --backend hailo`) into nested keys.
- **`load_and_build`** loads the config, without `local.yaml` when `use_local` is false. It then applies the overrides, builds the pipeline and returns both. It raises if the build fails, and has no fallback of its own; the callers below decide.

**Start-up** (in `__main__.py`; step 1 is B5's, steps 2 to 4 are lead's):

1. If the base config sets `local_file`, take `serve.lock` in that file's folder and hold it until the process ends.
   - Use the same file locking as `sayguard/chiplock.py`, called directly on that path; `SAYGUARD_CHIP_HELD` does not skip it. The lock goes away when the process ends, however it ends.
   - If another process holds it, print who (`chiplock.holder(path)`) and exit with code 2.
   - This is what keeps two SayGuard processes off one state folder.
2. `load_and_build(path, overrides)`.
3. If that raises, `load_and_build(path, overrides, use_local=False)`, and pass the first error to `create_app` as `config_error`.
4. If that raises too, the base config itself is broken: exit with the error.

**Rebuild:** see section 3.

**Writing local.yaml.** Code writes `local.yaml` only through `update_local(cfg, fn)`, which:

- reads the file, lets `fn` change the dict in place, and writes it back;
- lets one writer in at a time, inside the process. Readers in the process (`read_local`, `effective`, `load_config`) take the same lock, so no in-process handle is open while the file is replaced;
- writes atomically: a temporary file, then `os.replace`. On Windows, `os.replace` fails while another program (an antivirus scanner, an indexer) has the file open, so it retries for up to 2 s before giving up;
- writes UTF-8 YAML, keeping keys in their order;
- keeps every key that `fn` did not touch.

**Further rules for local.yaml**

- **Only the SayGuard server process writes `local.yaml`.** The one exception is `reset-pin` (section 4), which first makes sure SayGuard is stopped. Two SayGuard processes never share one `local_file`; `serve.lock` (Start-up, above) enforces this.
- **Never build `local.yaml` from `rt.cfg`.** In memory, `rt.cfg` holds each camera's playable URL with its password (section 3). Settings go to disk, and to API responses, only from `read_local()` or the base file.
- **If `local.yaml` is not valid YAML,** it is renamed to `local.yaml.bad-<time>`. SayGuard then starts from the base config, and `config_state` reports it (section 7).

**How a change takes effect**

- Cameras and zone names need a new pipeline, so they go through `rebuild()` (section 3).
- `notify`, `shifts`, `alarm` and `lan` are read through `effective(cfg)` when they are needed; `auth.api_keys` through `read_local(cfg)` (section 4).
- `lan` takes effect at the next start (section 5).
- A rule's sensitivity (B12) is not a setting in `local.yaml`: it is a field of the rule in `rules_file` (below), so it needs no rebuild, and it also works on a config without `local_file`.

**Top-level keys.** Each key has one owner, and a package writes only its own keys:

| Key | Owner | Contents |
|---|---|---|
| `cameras` | b1 (B4) | The camera list (section 3). |
| `camera_next` | b1 (B4) | The number for the next camera id. It is always more than the highest `camNN` in `local.yaml`, the base config, the rules in `rules_file` and the events in `events_db`, so ids are never reused, even after a corrupt `local.yaml` was set aside. |
| `zones` | b1 (B12) | Zone names, merged into the base `zones`: `{<zone id>: {zh, en}}`, written by `PATCH /api/zones/{id}` (below). |
| `shifts` | b1 (B12) | Shifts (format below). |
| `sensitivity` | b1 (B12) | Not used. B12 made sensitivity a field of each rule (below). |
| `setup` | b1 (B8) | Wizard progress and the chosen mode. |
| `alarm` | b1 (B3) | Alarm sound settings. |
| `lan` | b1 (B5) | `enabled: true \| false` (section 5). |
| `auth` | b1 (B5) | API key hashes (section 4). The PIN is not here: B5 keeps it in its own file in the state folder. |
| `peers` | b1 (B14) | Other SayGuard hosts and their keys. The keys are stored secrets (section 3). |
| `notify` | c1 (C6) | Alert outputs and who gets which alert (section 11). |
| `dashboard` | b1 (B16) | `chip_numbers: auto \| hide \| show`. With `hide` the dashboard, the tiles and the status page leave out the chip's numbers: frame rates, times per batch or request, capacity and the load estimate. `auto`, the default (also for a missing or unknown value), hides them whenever a model of the config runs on the UGen300: a `hailo` backend for the detector, the language model or speech, or `clip_hailo` for the check. Measured chip numbers are never shown to others (AGENTS.md section 8, item 9). `/api/config` gives the result as `hide_chip_numbers`; `/api/state` keeps every number. Usually set in a base config, not in `local.yaml`. |

Any other top-level key overrides the base config key of the same name. Tell lead before adding one, so it gets a row here.

**Shifts.** C6 routes alerts by shift and B12 edits the shifts, so the format is fixed here:

```yaml
shifts:
  - id: day                        # [a-z0-9_]+, unique
    name: {zh: "早班", en: "Day shift"}
    start: "06:00"                 # local time, HH:MM
    end: "14:00"
  - id: night
    name: {zh: "夜班", en: "Night shift"}
    start: "22:00"
    end: "06:00"                   # end before start: the shift runs past midnight
```

- A shift includes `start` and excludes `end`.
- `start` equal to `end` is not allowed.
- When shifts overlap, a moment belongs to the first matching shift in the list.

`sayguard/shifts.py` (b1, written by B12) has `current_shift(cfg, ts) -> str | None`, which reads `effective(cfg)` on every call, so a shift edit counts at once. It is there for C6 (#41), which does not call it yet. It never raises: when the settings cannot be read just now (`local.yaml` held by another program, a base config moved away or broken), the default shifts are used, and `GET /api/shifts` says why in `error`.

- **Defaults.** While neither `local.yaml` nor the base config has `shifts`, these are in force: 早班 (`day`) 06:00–14:00, 中班 (`evening`) 14:00–22:00 and 夜班 (`night`) 22:00–06:00.
- **Checks.** `id` matches `[a-z0-9_]+` (at most 32 characters) and is unique. `name` has `zh`, `en` or both, each 2 to 20 characters without control characters or broken ones (a lone UTF-16 half). 1 to 8 shifts: an empty list would leave nothing to route by and no way back to the defaults from the dashboard. `start` and `end` are `HH:MM`; `24:00` is stored as `00:00`. In a hand-written `local.yaml` they may be left unquoted: YAML 1.1 reads `23:00` as the base-60 number 1380 (`07:00` stays text), which is taken back as 23:00. A smaller number (`start: 22`) is an hour without its minutes and is refused, as is any number sent to `PUT /api/shifts`.
- **Checks for the parser, on `PUT /api/shifts` only,** and only for names not already in force (the dashboard's editor sends the names back unchanged): no name that overlaps another shift's as the parser matches shift names (夜班 next to 深夜班, 夜間班 next to 夜间班: a sentence could not tell them apart), and none that the parser finds in ordinary rule sentences (`PLAIN_RULES` in `shifts.py`, such as "Alert"). The same name for two shifts is refused even when both are in force. A hand-written list is checked for the format only, so C6's routing never loses a shift because the parser would mix up two names.
- **A list that fails the checks** (a hand edit) is not used: the defaults are, and `GET /api/shifts` says why in `error`.
- **`GET /api/shifts`** answers `{shifts, saved, error, saves_settings}`; `saved` is true when `local.yaml` has its own list. **`PUT /api/shifts`** `{shifts: [...]}` replaces the whole list after the checks: 422 `invalid_shift` (also for a new shift name that holds a zone's id or name, as the parser matches names: 大門, 大門班 or "Gate shift" next to the zone 大門 / Gate, which could never be said; a shift name inside a zone's name, 夜班 next to 夜班休息區, is fine; the same for a shift name that holds a camera's name, "Dock shift" next to a camera called "Dock"), 409 `settings_off` on a config without `local_file`, 503 `config_unreadable` (with `Retry-After`) when the settings cannot be read just now; a body that is not `{shifts: [...]}` is a 422 before any of these. It is an ordinary write, not a rebuilding one.
- **Spoken shifts.** `/api/rules/parse` passes the shifts to the rule parser (`parse(..., shifts=)`), so 「夜班進 A 區沒戴安全帽超過 5 秒要警報」 gets the night shift's window. `scripts/eval_rules.py` parses the same way.
  - A clock time the sentence states wins over a shift name. Only an hour that could be morning or evening (1 to 12 with no 晚上, 早上, am or pm) and starts outside that shift is a time problem (「夜班10點以後」 would read 10:00), since nothing tells which the owner meant; a time said plainly wins even outside the shift (「夜班晚上9點到早上6點」 is 21:00–06:00). Next to a clock time, a shift left out is still a time problem (「晚上8點以後A區不能有人，夜班除外」 would otherwise cover the night shift), and when the hour could be morning or evening so is every shift problem below except who gets the alert (「早班和中班10點以後」). An open end inside the shift ends with the shift instead of at 06:00: 「早班10點以後」 is 10:00–14:00.
  - A shift joined to another time word (「白天和夜班」, 「下班後和夜班」, "the night shift and weekends") is a time problem too: the shift alone would quietly narrow the rule.
  - Shift names are looked for only outside the zone and camera names: a zone called 夜班區 stays a place.
  - A shift word the site does not have (小夜班, 深夜班, 大夜, 白班, 白天班, 下午班, 甲班, 第三班, "graveyard shift", "late night shift", "3rd shift", "PM shift", "on nights") and a shift used as the edge of a time (「夜班結束後」, 「早班下班後」, 「下夜班」, "after the night shift", "once the day shift is over") are reported as problems on the confirmation card, so the rule cannot be activated until the owner says the times or picks one on the card (while such a problem is open, no quick pick shows as chosen, "any time" included).
  - So are a shift left out (「除了夜班以外」, 「非夜班」, 「沒有夜班的時候」, "except on the night shift": the opposite window) and two or more shifts in one sentence (「早班和中班」, 「日夜班」, 「早中班」, "the day and evening shifts"): a rule has one time window.
  - The lists of such words are never complete, so the parser also reports any word of leaving out or of an edge in the few characters after a Chinese shift name, up to the next comma (「夜班例外」, 「夜班免戴」, 「夜班不用戴」, 「夜班還沒開始」; 前 and 後 only right after the name and before any place: 「早班上班前」, 「早班過後」, 「夜班最後一小時」, but not 「夜班時有人進入A區後」), and a word of leaving out in an English shift's own clause ("not required in Zone A on the night shift", "skip the night shift", "the night shift is exempt"; not "…, ignore forklifts"). An end time or a part of the shift is reported the same way (「夜班凌晨2點以前」, 「夜班到凌晨2點」, 「夜班後半段」, 「夜班頭兩小時」, "on the night shift until 2 am"), and so are 「夜班不適用」, 「夜班外的時間」, "when it isn't the night shift" and "the night shift doesn't need…". 「還沒戴安全帽」 next to a shift is no edge. A wording it still misses gets the shift's window, which the card shows (「夜班 22:00–06:00」) before the owner activates the rule.
  - `/api/rules/parse` also answers `time_problems`: the problems (also in `problems`) that only concern the time. When the owner picks a time on the card, the card drops them.
  - A shift name as part of a person or a group (「夜班班長說」, 「夜班長說」, "the night shift supervisor") or as another thing (「早班車」, 「早班機」, 「中班表」) names who or what, not when: it gives no window and no problem.
  - After a verb of telling (「通知夜班」, 「提醒夜班」, "tell the night shift") the shift is who gets the alert, which a rule cannot choose yet (C6), and the owner may also have meant the shift's hours: a time problem, settled by picking a time on the card.
  - Spoken language has more ways to say these than the parser knows. Whatever the sentence, the confirmation card shows the time window the rule will have, with the shift's name, before the owner activates it.
  - When the shifts cannot be read just now (`local.yaml` held by another program, the base config moved away or hand-edited into invalid YAML), parsing uses the default shifts rather than failing.
  - The rule stores the window itself, so changing a shift later does not move the rules made from it.

**Zone names (B12).** `PATCH /api/zones/{id}` `{zh?, en?}` renames a zone. The names go to `local.yaml`'s `zones`, and the write rebuilds (section 3), so the parser, the speech model's words and `config_id` follow. A camera is pointed at a zone with B6's `PATCH /api/cameras/{id}` `{zone}`; zones are not added or removed through the API.

- The length and control-character check below applies to every name sent; the other checks only to the names that change: the zone's id and a name sent back unchanged are not compared with anything (so aisle_1 next to aisle_10 can still be renamed).
- A name is 2 to 40 characters without control characters or broken ones (422 `invalid_zone_name`). It may not be a name the rule parser would mix up with another zone (422 `duplicate_zone_name`, whose message names that zone): one in which another zone's id or name is found, or one found in another zone's name. The parser decides, so case, full width, simplified characters, spaces and a trailing 區 all count: with a zone 大門, the names 大門區, 大門外 and 大门 are refused.
- A name the parser would find in ordinary rule sentences (`PLAIN_RULES` in `shifts.py`: "in", "Hat", 安全) would put the zone into nearly every spoken rule: 422 `invalid_zone_name`.
- A name the parser would find inside a shift's name (夜班區, whose trailing 區 is optional; 早班; "Night") would take every spoken shift: 422 `zone_name_is_shift`. A name that only holds a shift name (夜班休息區) is fine.
- A rename to the names the zone already has answers 200 without a rebuild.
- **Camera names (B12).** `POST /api/cameras`, and `PATCH` when the name changes (the dashboard sends it back with every move), refuse a camera name the parser would find inside a shift's name ("Night", 夜班, even a single "y" inside "Day shift"): 422 `camera_name_is_shift`. The parser blanks camera names out before it looks for shift names, so such a camera would swallow every spoken shift.
- A name from which the parser reads a time on its own or after "at" (夜間停車場, 下班後休息室, "After Hours Store", "Night Store" as in "at Night Store") would give every rule about the zone a time window: 422 `invalid_zone_name`. So would a name from which it reads the rule's kind, a count, a duration or a low severity (安全帽倉庫 or "Helmet Store" would make every rule about the zone a hard-hat rule, 記錄室 would only log its alarms). A name that only raises the severity is fine (危險區, 緊急出口, "Danger Zone": rules about the zone are high, which the card shows), and objects are looked for outside zone names, so 堆高機停放區 is fine too.
- Rules made before a rename keep the name and the alert message they were made with (both are text written when the rule was parsed); the rule list's "where" shows the zone's current name.
- A name that overlaps the name of a camera in another zone: 422 `duplicate_zone_name` (the message names the camera). A rule naming both would scope to that camera and this zone, which cover nothing together. Only a zone rename checks this; camera writes (B6) do not, and such a rule then shows "no camera matches this scope" on the card.
- An entry of `local.yaml`'s `zones` that is not a mapping (a hand edit such as `yard: Yard2`), and a `zh` or `en` in it that is not text, are left out when the configuration is read, with one warning in the log; the base zone stays, and a rename replaces the entry. The merge itself stays key by key (B4), so an id the base config does not have is still added.
- 404 `unknown_zone`; 409 `site_mode` in warehouse mode, whose zones are floor-plan polygons kept in the configuration file; 409 `settings_off` without `local_file`.

**Sensitivity (B12).** Each rule has `sensitivity`: `low`, `medium` (the default) or `high`. It is a field of the rule in `rules_file`, set with `PATCH /api/rules/{id}` `{sensitivity}` (which may also carry `enabled`).

- `medium` is how every rule worked before B12, so a rule saved without the field behaves as it always did.
- `min_duration_s` is stored as the current level's value. Switching rescales it from the medium value: `low` ×2, `high` ×0.5. A duration the sentence states ("超過 5 秒") is the medium value. It must be a finite number: a switch that would make it infinite answers 422, and so does a rule that sends one.
- `low` also counts only confident detections: a confidence of at least 0.35, the tracker's own measure (`sayguard.tracking.LOW_CONF`: a detection this sure starts a track). This holds for people and for open-vocabulary objects, which are reported from 0.20. `medium` and `high` count every detection the detector reports (`detector.conf`, `open_vocab.conf`); it reports nothing below those, so `high` cannot count more than `medium`. Per-camera mode only: warehouse mode's evaluation (`RuleEngine.evaluate_site`) does not apply it, so there only the duration changes.
- These values are the owner's choices, not tuned on any data set.
- Sensitivity is per rule, not per camera (the task allows either). A rule that covers one camera gives that camera its own level, and the card is where the owner already sees the rule.

## 3. Cameras, stored secrets and rebuilding the pipeline

### Camera fields (B4)

These fields are used both in `local.yaml` under `cameras` and in `/api/cameras`.

| Field | Type | Notes |
|---|---|---|
| `id` | string | Assigned by the server from `camera_next` (`cam01`, `cam02`, …). A POST that sends an `id` answers 422. **Never reused, even after the camera is deleted**, because rules and events refer to it. |
| `name` | string | Shown on the tile. Required. |
| `zone` | string | A key of `zones`. Required: the wizard offers a default. |
| `brand` | string | `hikvision`, `dahua`, `uniview`, `hanwha`, `vivotek`, `xmeye` or `custom`. |
| `ip` | string | A bare host name or IP address: no scheme, no `/`, no `@`. Not used for `custom`. |
| `port` | int | RTSP port. Default: 554. |
| `channel` | int | Starts at 1. Default: 1. |
| `stream` | string | `sub` (default) or `main`. |
| `user` | string | May be empty. |
| `password_enc` | string | The protected password (below). Never sent to the browser. |
| `source` | string | `custom` only: a URL template without any user name or password (below). |
| `local_copy` | string | Optional (B16). A video file on this PC with the same footage as the camera's stream (`@work/...`, an absolute path or one relative to the repository). Written by hand in a config file, not through `/api/cameras`, and never sent to the browser: `/api/config` says only `has_local_copy: true`. Used by `POST /api/cameras/local-copy` ("The local copy", below). |

**How cameras are stored**

- A camera without `brand` (as in the Stage I configs) counts as `custom`.
- Cameras in the base YAML are first-run defaults:
  - While `local.yaml` has no `cameras` key, the base list is used.
  - The first change through the API writes the whole list to `local.yaml`.
- In warehouse mode (the base config has a `site:` block), cameras come from the config file only. Writes to `/api/cameras` answer 409 with an explanation.
- Zero cameras is a valid setup: `serve` starts, and the dashboard offers the wizard.

**What the pipeline gets**

`load_config` (B4) fills in `source` for every camera in memory, using `sayguard.cameras.source_for(cam)`:

- For branded cameras, the URL is built from the brand template.
- For `custom`, the template is filled in.
- The user name and the decrypted password are URL-encoded with `urllib.parse.quote(value, safe="")`. Then a `/`, `@` or `:` in them can never change which host the URL points to.

So `pipeline.py` keeps reading `c["source"]` as it does today.

- The filled-in URL lives only in memory. It is never written to disk, logs or API responses. Never log the config.
- **A camera whose stored password cannot be decrypted on this PC** stays in the camera list with `source: None` and `needs_password: True`.
  - The pipeline does not start a camera whose `source` is `None`. Lead adds that check to `pipeline.py` before B4 needs it.
  - `build_state` (B4) lists the camera with `online: false` and `reason: "needs_password"` (section 7).

**URLs SayGuard opens on request**

This covers a `custom` source, `/api/cameras/test` and `/api/cameras/nvr-channels`.

- Only `rtsp://`, `rtsps://`, `http://` and `https://` are accepted. Anything else answers 422.
- This matters because FFmpeg also accepts schemes such as `file:` and `concat:`. Through a service running as LocalSystem, those would read any file on the PC.
- A video file (`@work/…`) can be a source only in a config file, never through the API. The demos use this.
- `ip` must be a bare host name or address (above). A value with a scheme or a path answers 422.
- **The test endpoints use only what the request sends.**
  - `/api/cameras/test` and `/api/cameras/nvr-channels` never fill in a stored password.
  - To test a saved camera without retyping its password, use `POST /api/cameras/{id}/test` with no body. It tests exactly the stored address.

**What a camera test answers** (B6)

- Fields that make no URL answer 422 `{code, message}`: `invalid_ip`, `invalid_port`, `invalid_url` (a `file:` URL among them), `invalid_channel`, `single_channel`, `unknown_brand`, `credentials_twice`, `invalid_stream`, `invalid_credentials` (a control character in the user name or password) and `field_too_long`. This replaces the 400 with a Chinese text that `/api/cameras/test` and `/api/cameras/nvr-channels` answered before B6 (lead's decision in the first review of PR #79, item 3). `POST` and `PATCH /api/cameras` check the fields with the same function, in the same order, and answer the same codes, so fields the test accepts are fields a save accepts:
  - the address is a bare host or IP address with an optional `:port`; a pasted `rtsp://` or path is `invalid_ip` in both;
  - a `port` out of 1–65535 is `invalid_port` even when the address carries its own `:port`;
  - `stream` is `sub` or `main` (an empty one is `invalid_stream`); a custom URL is one stream, so any `channel` but 1 is `single_channel`;
  - a control character in the user info of a custom URL (raw or as `%0D%0A`) is `invalid_credentials`.
  The test has no name or zone, so a save may still answer `unknown_zone` and the like. A `PATCH` checks the camera as it would be after the patch: a field the patch does not send keeps its stored value, except that a custom camera's stored channel, port and stream (a custom URL has none of them; a camera made custom leaves its brand's behind) are not checked, so they never block a rename. A channel, port or stream the patch itself sends is checked. A custom URL with the port `:0` is `invalid_port`, as a brand's `:0` is. A `PATCH` that sends no `source`, `user` or `password` (a `null` `source` or `password`, and a `source` equal to the stored one or to the one `GET` shows, count as not sent) keeps a custom camera's stored URL as it is, without checking it (a camera from the config file may play a video file, which the API never accepts): a stored `rtsp://192.0.2.10:0/live` still lets `{"name": …}` answer 200, while the same patch with a `password` checks the URL and answers 422 `invalid_port`. The test's `custom_url` makes any brand a custom camera, while a save refuses a `source` for a brand other than custom. When one field has two problems (too long and a control character), which code comes first is not promised. Only reachable through the API, not from the dashboard: the test ignores fields it does not know (a save's `source` among them; the test takes `custom_url`), a `null` password in the test or the NVR scan is FastAPI's own 422 without a `code`, and the NVR scan reads `ip` with the same address rules (no scheme, path or user info) but does not check the `port` field first (a `:port` in `ip` wins over `port`). A custom camera's `port` and `stream` are checked but not used: its URL carries its own port, and has one stream.
- A test that ran answers 200. `{"ok": true, …}` carries `width`, `height`, `latency_ms` (time to the first decoded frame), `snapshot_jpeg_b64`, `snapshot_blurred` and `complete`. `{"ok": false}` carries one of three `code`s:
  - `unreachable`: the TCP connect to the address failed, or the address is not a name that can be looked up (a typo such as `192.168..10`).
  - `bad_credentials`: the camera answered an RTSP DESCRIBE (or, for `http(s)` streams, a GET) with 401 although the user name and password were sent as it asked (Basic, or Digest with MD5 or SHA-256), or the URL carries none. A 401 to an answer marked `stale` never counts. RTSP: the answer to a Digest challenge goes on the connection the challenge came on (live555 keeps a nonce per connection), and a 401 to it counts only when it went there; a camera that says it closes the connection after its challenge (`Connection: close`) gets the answer on a new one, and a 401 there counts too. `http(s)`: an answer on a new connection counts as well, as FFmpeg's HTTP client itself answers a 401 on a new connection.
  - `no_video`: connected, but no picture. `hint: "not_found"` when the camera answered 404 (a channel or stream it does not have); `hint: "no_answer"` when not a byte came back within 10 s, the connection closed without one, or a web server answered the RTSP request (a wrong port); no hint when FFmpeg gave no frame. An answer this check cannot read (another protocol, a dialect) is left to FFmpeg.
- These checks run before FFmpeg opens anything. OpenCV opens one FFmpeg stream at a time for the whole process, so most wrong addresses, wrong passwords and wrong ports no longer hold up the cameras that are reconnecting. Left to FFmpeg, which then decides (a wrong password there reads as `no_video`):
  - a Digest challenge SayGuard does not answer (`MD5-sess`, `SHA-512-256`, or a realm, nonce or opaque that is not ASCII) or answers only in part (qop `auth-int` alone), and a challenge marked `stale`;
  - an RTSP camera that closes the connection after its challenge without saying so, and does the same again on the new connection (the check answers the new connection's own challenge once, there);
  - another status (403, 454, 503 and so on), an answer this check cannot read, TLS it cannot speak;
  - a check that has not decided within 30 s.
- **One probe at a time.** `/api/cameras/test`, `/api/cameras/{id}/test`, `/api/cameras/nvr-channels` and B15's `/api/cameras/onvif-discover` and `/api/cameras/onvif-stream` share one lock. While it is taken, each answers 409 `probe_busy` at once. An NVR scan starts nothing more after 60 s (below).
  - `POST /api/cameras/{id}/test` may answer before it takes the lock: 503 `starting`, 404 `unknown_camera`, 409 `needs_password` (the stored password cannot be read on this PC), 422 `not_network` or `invalid_url`, or 422 with the code of a stored field that makes no URL (`single_channel`, `invalid_ip`, `invalid_port`, `unknown_brand` and the like, for a hand-edited `local.yaml`). Its two 409s are told apart by `code`.
- **The thumbnail.** It is the first frame without FFmpeg's grey fill. An H.265 stream joined between two key frames decodes as flat grey until the next key frame, so the test reads on for about 5 s more (a stream that stalls adds one read timeout); `complete: false` says the picture may still be partly grey. While the dashboard blurs faces (`privacy.blur_faces`, on by default), the thumbnail is pixelated as a whole, 16 blocks across, because the test runs no detector to find the faces.
- A test takes a few seconds. At worst:
  - the check before FFmpeg ends within 30 s (4 s per connect, tried for each address the name resolves to, 10 s per answer, up to three requests);
  - FFmpeg then takes up to 8 s to open, 8 s for the first frame, about 5 s more for a whole one, and one more read timeout (8 s) if the stream stalls;
  - that is about a minute (the dashboard waits 90 s), plus the DNS lookups of a host name and any wait behind reconnecting cameras in FFmpeg's open queue.

**What an NVR scan answers** (B9, `POST /api/cameras/nvr-channels`)

The body is `{brand, ip, port, user, password, max_channels}`; `max_channels` is 1–64, 32 by default. Only brands whose preset has a channel can be scanned (`hikvision`, `dahua`, `uniview`, `xmeye`); `custom`, `hanwha` and `vivotek` answer 422 `single_channel`, and the fields answer the 422 codes above. Some NVRs lock an account after a few failed logins, so **the user name and password are checked once, before anything else**:

1. A TCP connect to the address.
2. **The login, once.** Channel 1 is asked with an RTSP DESCRIBE without credentials. When it answers 401, the one DESCRIBE with the credentials goes on the connection the challenge came on (Basic, or Digest with MD5 or SHA-256). A 401 to it stops the scan: `{"ok": false, "code": "bad_credentials"}`, and no channel is asked with that password. A channel that answers neither 401 nor 2xx without credentials (404: no camera there) passes the question to the next channel. XMEye carries the credentials in its path, so its first DESCRIBE is the one request with them.
   - An NVR that closes the connection after its challenge without saying so is asked for the challenge again, without credentials, on a new connection.
   - When the check cannot tell, nothing more is asked: `{"ok": false, "code": "login_unknown"}`. That happens for a Digest it cannot answer or answer for sure (`MD5-sess`, `auth-int` alone, `stale`), an answer it cannot read, a connection closed again after the second challenge with a 401 on a third, or the time running out.
3. **The other channels**, 8 at a time, each with the check of the connection test above, using the credentials just checked.
4. **A thumbnail** of each channel that answered 200, or whose answer the check could not read, 8 at a time. FFmpeg reads one picture as the connection test does, pixelated while the dashboard blurs faces.

Nothing is started after 60 s from the start of the scan (the TCP connect and the login count too). What is running then still finishes, so a scan takes about a minute and a half at worst, and the dashboard waits 150 s.

The answer is always 200:

- `{"ok": false, "code", "message", "brand", "ip", "port", "channels": []}`, with `code` one of `unreachable` (the TCP connect failed), `bad_credentials`, `no_answer` (nothing answered as an NVR: the port) or `login_unknown`.
- `{"ok": true, "login", "brand", "ip", "port", "channels": [...]}`.
  - `login` is `checked`, `not_needed` (channels answer without a login) or `not_checked` (no channel answered 401 or 2xx).
  - `ip` and `port` are the address as `POST /api/cameras` stores it, so the dashboard can tell which channels are already added.
  - Each channel has `channel`, `online`, `code` and `url` (redacted). A channel with a picture also has the test's `width`, `height`, `latency_ms`, `snapshot_jpeg_b64`, `snapshot_blurred` and `complete`.
  - `online` is true when a picture came (`code` null), or when the channel answered 200 but the time ran out before its picture was read (`code: "not_scanned"`, no thumbnail).
  - Otherwise `code` says why: `not_found` (404: no camera on this channel), `no_video` (it answered, but FFmpeg read no picture), `no_answer`, `unreachable`, `bad_credentials` (this channel refused the password the login accepted), `unknown` (an answer the check could not read, and no picture), or `not_scanned` (not asked before the time ran out).

**What a scan sends to the NVR.** It changes nothing on the NVR. SayGuard's own requests are RTSP DESCRIBE only. The thumbnails are FFmpeg's ordinary RTSP read (OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN), the same as the connection test and the cameras' own streams.

One gap: when channel 1 answers 2xx without a login (`not_needed`) and another channel then asks for one, that channel gets the typed credentials unchecked, once each.

**Adding several cameras at once** (B9, `POST /api/cameras/batch`)

- The body is `{"cameras": [...]}`: 1–64 objects of the kind `POST /api/cameras` takes.
- Every camera is checked as `POST /api/cameras` checks one, before anything is saved.
- One refused camera refuses them all: 422 with its code. Its `message` starts with `Camera N: `, N counting from 1.
- Otherwise they get consecutive ids, are saved together and applied with one rebuild: 201 `{"cameras": [...]}`, each as `GET /api/cameras` lists it.
- The dashboard's NVR picker adds the ticked channels with it.

**Finding ONVIF cameras** (B15, `POST /api/cameras/onvif-discover` and `POST /api/cameras/onvif-stream`, in `sayguard/onvif.py`)

Hikvision turns ONVIF off by default from firmware v5.5.0, so this is an extra: the brand presets stay the main way in. Both requests only read. They change nothing on a device.

- `POST /api/cameras/onvif-discover` (no body) sends one WS-Discovery Probe for `dn:NetworkVideoTransmitter` to 239.255.255.250:3702 and collects the answers for 3 s.
  - The Probe goes out twice, 0.25 s apart, with UDP TTL 1. It goes out on each interface whose IPv4 address is not globally reachable: Python's `is_private`, which covers 10/8, 172.16/12, 192.168/16 and the documentation ranges such as the demo cable's 192.0.2.0/24. It never goes out on loopback, link-local or a public address. It carries no credentials.
  - The answer is 200 `{"devices": [...], "more": bool}`: at most 64 devices, one per IP address that answered, in IP order. `more` is true when more answered.
  - Each device has `ip` (the address that answered), `brand` (a brand id guessed from its name, hardware or manufacturer scopes, or `""`), `name` and `model` (at most 80 characters each), and `xaddr`. `xaddr` is the first of its XAddrs on that same IP address, else `http://<ip>/onvif/device_service`; an XAddr on another host is never used.
  - Answers are untrusted. A datagram over 32 KB, XML with a DOCTYPE (so no entity is ever expanded) and an answer to another Probe (`RelatesTo`) are dropped.
  - `SAYGUARD_ONVIF_PROBE_TARGET=<IP>:<port>` sends the Probe unicast there instead of to the group: tests and fake devices on 127.0.0.1. A value that is not an IP address and a port sends nothing.
- `POST /api/cameras/onvif-stream` with `{xaddr, user, password}` asks the device at `xaddr` for its lowest-resolution stream, as the sub-stream. It calls GetSystemDateAndTime (the device's clock, never with credentials), GetCapabilities (where the media service is), GetProfiles, and GetStreamUri (RTP over RTSP) for the profile with the fewest pixels.
  - `xaddr` must be `http(s)://<IP address>[:port]/path` without user info, else 422 `invalid_xaddr`. The field codes above apply too (`field_too_long`, `invalid_credentials`).
  - **The credentials go to that device only, and are tried once.** Each call is sent first without them. Only a call the device refuses for a login (401, 403, or a `NotAuthorized` fault) is sent again with them: a WS-Security UsernameToken with PasswordDigest, plus HTTP Digest (or Basic, when that is all the device offers) when it asked for one. If the device refuses that one try, nothing more is asked (`bad_credentials`). Once accepted, later calls carry them at once.
  - A media service or stream address on another host is moved to the device's own address (same port and path). So the credentials and the stream never go to a host the owner did not pick.
  - 200 `{"ok": true, "ip", "uri", "width", "height", "profile", "profiles", "rewritten"}`. `uri` carries no credentials; `rewritten` says its host was moved.
  - 200 `{"ok": false, "code", "ip"}`, with `code` one of:
    - `unreachable`: the TCP connect failed;
    - `no_answer`: no answer in time, or the 20 s budget ran out;
    - `not_onvif`: not a SOAP answer, or GetProfiles failed;
    - `needs_login`: the device asks for a login and none was typed (nothing was sent);
    - `bad_credentials`;
    - `login_unknown`: an HTTP challenge SayGuard cannot answer (the credentials were not sent);
    - `no_profile`: no profile, or no usable stream URL;
    - `uri_has_credentials`: the stream URL carries a user name or password, so it is not taken.
  - The whole request ends within 20 s: each connect waits up to 4 s and each read up to 6 s, and a device still sending at 20 s is cut off (`no_answer`). An answer over 256 KB counts as not ONVIF.
- Both hold the probe lock (409 `probe_busy`), need a login like every write, and take no write-gate hold.
- In the dashboard (the add-camera dialog and the wizard's step 2):
  - "Find ONVIF cameras" lists the devices.
  - "Use" fills in the likely brand's preset with the device's IP address (brand unknown: custom).
  - "Get the ONVIF sub-stream" fills in `uri` as a custom URL. The owner then tests and adds the camera as usual.
  - When nothing answers, the dialog says Hikvision turns ONVIF off from v5.5.0 and leads back to the brand presets.
- Not tried on a real ONVIF camera (none is available). It was tested with a fake responder and a fake ONVIF device on 127.0.0.1 (`tests/test_camera_onvif.py`).

**Credentials are split out before anything is stored**

The server recognises user names and passwords in two forms:

- user info before the host (`user:pass@`). The host starts after the *last* `@`, because a password can contain one.
- query or path parameters, case-insensitive. The full list:

  > `user`, `username`, `usr`, `login`, `loginuse`, `password`, `pass`, `passwd`, `pwd`, `pw`, `psw`, `loginpas`, `auth`, `token`, `key`, `secret`, `sig`

  XMEye puts them in the path, and cheap IP cameras use `loginuse`/`loginpas`.

The server moves the values into `user` and `password_enc`, and leaves the placeholders `{user}` and `{password}` where they were. For example:

```
rtsp://{user}:{password}@cam-host:554/Streaming/Channels/102
rtsp://cam-host:554/user={user}&password={password}&channel=1&stream=1.sdp
```

`source_for` fills them in. If a second credential parameter is still left in the URL after that, the request answers 422.

**Redaction.** `sayguard.sources.redact(url)` hides every form in that list wherever it appears, and logs and API responses show camera URLs only through it.

- B4 extends today's `redact`, which only hides `user:pass@`.
- C4 uses the same function.
- Webhook URLs are never logged at all, not even redacted. Logs name a webhook output by its id (section 11).

**Stored secrets are write-only.** These count as stored secrets, and all of them are kept with `dpapi.protect` (below):

- camera passwords;
- peer keys (B14);
- webhook URLs and webhook signing secrets (C6, section 11).

For all of them:

- The API takes the value on POST or PATCH and never returns it. Responses carry `has_password` (or `has_key`, `has_url`, `has_secret`) as true or false.
- PATCH without the value keeps the stored one. An empty string clears it.
- **Changing where a secret is sent clears it.** If a PATCH changes a camera's `ip`, `port`, `brand` or `source`, or a peer's URL, and does not bring the secret again, the stored one is dropped. Otherwise a changed address would send the old password to a new host.
- **A secret that cannot be decrypted** on this PC (for example after the state folder was copied from another PC) is treated as missing. The camera shows `needs_password`, and the peer or webhook output is paused with `needs_secret: true` until the owner enters it again.

### Stored secrets: `sayguard/dpapi.py` (b1, B4)

```python
protect(secret: str) -> str       # "dpapi:<base64>"
unprotect(token: str) -> str      # ValueError for anything it cannot read
```

- **On Windows** it uses `CryptProtectData` with `CRYPTPROTECT_LOCAL_MACHINE` and `CRYPTPROTECT_UI_FORBIDDEN`.
  - Any account on this PC that can read the token can decrypt it. That is what lets both the service (LocalSystem) and an administrator's manual run read it, and why the data folder is locked down (section 1).
- **A token only works on the Windows installation that made it.**
  - Reinstalling SayGuard on the same Windows keeps the secrets (C9).
  - Copying the state folder to another PC, or reinstalling Windows itself, loses them (above).
- **On other systems (CI)**, `protect` raises unless `SAYGUARD_TEST_SECRETS=1`. With that set, it writes `test:<base64>` instead. `unprotect` refuses `test:` tokens unless the same variable is set.

### Rebuilding the pipeline (B4)

Changing the cameras or the zone names rebuilds the pipeline while the server keeps running.

**`sayguard.cameras.rebuild(app, change) -> str | None`** (B4) is the one way to do it. B4's camera writes call it, and so do B12's zone writes (section 2).

- `change` is a function that edits the saved settings: it is passed to `update_local`.
- It returns `None` on success, or the reason the change was not applied.

**The write gate** (B4, a middleware in `sayguard/cameras.py`)

- **Shared holds.** Every request that changes state holds the gate shared for as long as it runs. "Changes state" means every write under `/api/` except:
  - the rebuilding writes below;
  - `/api/rules/parse`, `/api/report` and `/api/asr`;
  - `/api/cameras/test`, `/api/cameras/{id}/test` and `/api/cameras/nvr-channels`;
  - `/api/cameras/onvif-discover` and `/api/cameras/onvif-stream` (B15);
  - `/api/notify/test`.
- **The rebuilding writes** take no shared hold. Instead, `rebuild()` takes the gate exclusively.
  - They are every write that calls `rebuild()`, and only those. Their paths are kept in one list in `cameras.py`.
  - Today that list is `POST /api/cameras`, B9's `POST /api/cameras/batch`, `PATCH` and `DELETE /api/cameras/{id}`, and B12's `PATCH /api/zones/{id}`. B12's sensitivity is saved with the rule and does not rebuild. A package that adds a write calling `rebuild()` adds its path to that list in the same PR.
  - `rebuild()` waits for the shared holders to finish. While it holds the gate, other writes answer 503 with `Retry-After: 2`. So no write can land while the pipeline is being replaced, and a rebuild never waits on itself.
  - **A missing entry fails fast.** The middleware marks a shared hold in a context variable. `rebuild()` raises `RuntimeError` when its caller holds one, so a path left off the list fails a test instead of hanging.
- **Routers never take the gate themselves.**
- **Reads** keep being answered from the current Runtime.

**Steps.** `rebuild()` runs them in a worker thread that holds the rebuild lock (a `threading.Lock`, separate from the gate). The lock stays held even if the HTTP request that started the rebuild is cancelled.

1. Keep a copy of `local.yaml`, then apply `change` through `update_local`.
2. Stop the old Pipeline. This closes its chip handles (section 8). `/api/state` reports `config_state.code: "loading"` until step 4.
3. `load_and_build(rt.config_path, rt.overrides)`, which applies the same command-line overrides again.
   - **If it raises:** put the copy of `local.yaml` back and call `load_and_build` again. The request then answers with the reason.
   - **If that raises too:** call `load_and_build(…, use_local=False)` and do not save anything. The dashboard stays up, and `config_state` reports the error.
4. Install the new Runtime on `app.state` (section 4), with the fallback error if there was one.

**What has to hold during a rebuild**

- **A failed build leaks nothing.**
  - `Pipeline.__init__` and `SitePipeline.__init__` close everything they already opened before they re-raise, chip handles included.
  - `pipeline.py` and `site_pipeline.py` belong to lead, and lead adds this before B4 needs it.
  - B4 also checks the camera fields before building.
- **Shutdown and a rebuild never overlap.**
  - The shutdown handler first sets `app.state.stopping`. Then it waits up to 30 s for the rebuild lock, and stops whatever pipeline is current.
  - `rebuild()` refuses to start once `stopping` is set.
  - A rebuild that finishes its build after `stopping` was set stops its new pipeline instead of installing it.
  - So no pipeline is ever left running with nobody to stop it.
- **Stopping twice is harmless.** `Pipeline.stop()` and every `close()` may be called twice.
- **The fallback error clears** when a later build succeeds, which is the next camera change or a restart.
- **The camera list follows what is saved.**
  - `/api/cameras` lists `read_local()` (or the base list), never `rt.cfg`.
  - After a fallback, the camera that broke the build is still listed, so the owner can fix or delete it.
- **Open camera tiles follow a rebuild.**
  - `/stream/{cam_id}` looks up the camera in `current(app)` for every frame. A tile therefore keeps streaming after a rebuild that changes, say, only a password.
  - The stream of a deleted camera ends.
  - `config_id` changes when the camera list, names or zones change. This replaces #19's "config_id changes on every apply".
  - Open dashboards then fetch `/api/config` again and redraw the camera wall, the floor plan, the rule list and a draft's camera coverage in place (B6). They never reload the page: a reloaded page stays silent until someone clicks it (browser autoplay rules), so the alarm sound (B3) would miss the next alert.

**What B4 changes in `server.py`**

- Every existing endpoint, and the startup and shutdown handlers, read `current(app)` instead of the `pipe`, `cfg`, `cams`, `config_id` and other values that `create_app` captures today. This includes the `asr()` helper, which builds the speech model's vocabulary from the current config. Otherwise:
  - the rule parser checks against the old cameras;
  - a service stop shuts down the first pipeline rather than the running one.

  `/api/state` already goes through `build_state` (section 7).
- The `config_id` computation becomes a function, so the rebuild can call it.
- **The speech model**
  - It belongs to the process, not to a pipeline (section 9), and lives in `app.state.asr`.
  - Until A9's `transcribe` takes the vocabulary on each call, a rebuild that changes `site_vocabulary(cfg)` sets `app.state.asr = None`. The model loads on first use, so the next `/api/asr` builds it again with the new words.
  - B4 does not add methods to `asr.py`, which is a1's file.

**B4's tests**

- They swap the runtime, then check that `/api/config` lists the new cameras and that shutdown during a rebuild leaves no pipeline running.
- For streams, they test the per-frame lookup (the function given to `mjpeg()`, which reads `current(app)`) or drive the generator directly. An endless MJPEG response never completes in `TestClient`.

### The local copy (B16, #53)

It is for the cable between the demo laptops, or a camera network that fails.

- `POST /api/cameras/local-copy` (no body) is the owner's one click. Every camera that has a `local_copy` and whose network stream delivers nothing plays that file instead. A camera whose stream still delivers is left alone.
- The stream's own reader keeps reconnecting. Its first frame back ends the local copy, so the camera returns to its stream by itself when the cable is back.
- The outage stays recorded: the camera is offline as long as its stream is (section 10). Only the pictures come from the file.
- The answer holds camera ids only, never a path: `{"local": [...], "delivering": [...], "missing": [...]}`.
  - `local`: playing the copy after the call;
  - `delivering`: the stream still delivers, so it was left alone;
  - `missing`: the file is not on this PC.
- It changes no setting and needs no rebuild, so it works on any config. It is a write all the same: a session or a `write` key (section 4).
- A rebuild keeps the reader of an unchanged camera, and with it a local copy in use. Warehouse mode's synchronized files have no local copy.

## 4. HTTP API: routers, login and API keys

### Routers

Each package puts its endpoints in its own module, on its own `APIRouter`.

- `server.py` only adds `app.include_router(…)`. If the package runs a background worker, it also adds one `start(app)` call at startup and one `stop()` call at shutdown.
- `web/index.html` only adds a script line (section 12).
- b1 owns both files. Either ask b1 to add your line, or add it yourself and say so in the PR with `team.py say --to b1`.

| Module | Prefix | Owner |
|---|---|---|
| `sayguard/cameras.py` | `/api/cameras` | b1 (B4) |
| `sayguard/auth.py` | `/api/auth` | b1 (B5) |
| `sayguard/wizard.py` | `/api/setup` | b1 (B8) |
| `sayguard/peers.py` | `/api/peers` | b1 (B14) |
| `sayguard/status.py` | `/api/status` | c1 (C4) |
| `sayguard/notify.py` | `/api/notify` | c1 (C6) |
| `sayguard/server.py` | The endpoints that exist today | b1 |

**A router never keeps the pipeline it saw first.** It reads the current one on each request:

```python
from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool
from sayguard.runtime import Runtime, get_runtime
from sayguard.state import build_state

router = APIRouter(prefix="/api/status")

@router.get("/plain")
async def plain(request: Request, lang: str = "zh", rt: Runtime = Depends(get_runtime)):
    s = await run_in_threadpool(build_state, request.app)   # the same dict /api/state returns (section 7)
    ...
```

**Runtime** (`sayguard/runtime.py`)

- It holds:
  - `pipe`, `cfg`, `config_id` and `boot_id`;
  - `config_path` and `overrides`, which a rebuild applies again;
  - `config_error`, the reason for a fallback.
- `create_app(pipe, overrides=…, config_error=…)` puts one on `app.state.runtime`, and `__main__.py` passes the arguments.
- B4 replaces it whole when it rebuilds the pipeline, and never edits the old one.
- Treat `cfg` as read-only: it is what this pipeline was built from. Settings that need a new pipeline go through `rebuild()`, and the others are read through `effective(cfg)` (section 2), except API keys (`auth.api_keys`), which are read from `local.yaml` only (section 4).
- A background worker calls `sayguard.runtime.current(app)` each time it needs the pipeline.

**Rules for endpoints**

- **Blocking work.** `pipe.status()`, disk or network work goes in a plain `def` endpoint or in `run_in_threadpool`. Never put it straight in an `async def`.
- **Errors.**
  - The dashboard shows a string `detail` exactly as given (`errDetail` in `app.js`).
  - An error the owner will see therefore uses `HTTPException(status, {"code": "<snake_case>", "message": "<plain English>"})`, and the package's own script translates `code`.
  - b1 makes `errDetail` show `message` when `detail` is an object, in B4, the first task that returns such errors (`settings_off`). In the same change, the error that `api()` throws keeps `code` (section 12). Until then, routers return the English message as a plain string.
  - A plain string `detail` is otherwise only for errors that developers alone will see.
- **`ChipUnavailable`** (section 8) answers 503 with `Retry-After` set to its `retry_in_s`, or 30 when that is `None`.
  - `/api/asr` maps it. A9 adds this in its PR and tells b1.
  - The rule parser and the report already catch language-model errors and fall back to their code-only paths.
- **Names and times.** JSON field names are snake_case. Times are `ts`, in Unix seconds, as in `/api/events`.

### Login (B5)

**Who may write**

- **Writes need a session cookie or a `write` API key.** This applies to every write under `/api/`: POST, PUT, PATCH and DELETE.
  - The middleware in `sayguard/auth.py` checks it, so routers do not.
  - The only exceptions are:
    - logging in and logging out;
    - setting the first PIN while none exists (changing the PIN needs a session; the endpoint checks that itself);
    - local writes on a config without `local_file`, which has no login at all (section 2).
  - Login, logout and setup are open to anyone who reaches the server, so their body may be 4 KB at most and not chunked (else 413 `too_large`), before anything is read.
- **The first PIN** can only be set by a local request.
  - Until it is set, any local process could set it. We accept this risk: it exists only right after installation, while the installer's operator is at the machine, and the installer opens the wizard as its last step (C5).

**What is open without logging in**

- Reads (GET) and camera streams are open to local requests. From the LAN they need a session, a `write` key, or a `read` key for its five paths (D5, decided on 11/16 as #13's default); `/`, `/static/…` and `/favicon.ico` are open, so the page can ask for the PIN. A stream that is open already asks again every 3 s, so logging out, a PIN change or a revoked key ends it.
- On a config with a login (one with `local_file`), an `X-SayGuard-Key` that matches no key (or comes more than once) answers 401 `bad_key`, locally too, on every http path except `/`, `/static/…` and `/favicon.ico` (which need nothing); a config without `local_file` checks no keys. For WebSockets see below.
- `/api/auth/` paths that need a session, such as `GET /api/auth/keys`, answer 401 without one, locally too.
- `/api/docs` and the OpenAPI JSON need a session even locally (B14, section 12), except on a config without `local_file`.
- **A config without `local_file`** has no login: local requests may do everything. LAN requests answer 403 `lan_off`, except reads of `/`, `/static/…` and `/favicon.ico` (so the page itself loads); a login, logout or setup body that is too large answers 413 first; a WebSocket is closed with 1008.
- **WebSockets** (no package has one yet): the Host must be one LocalGuard accepts and an `Origin`, when one is sent, the same site (browsers always send one), local peers included, because browsers apply no same-origin rule to them and LocalGuard checks http requests only. Then a local peer may connect, and a LAN peer needs a session. Keys never let a WebSocket in; from the LAN, an `X-SayGuard-Key` that matches no key closes it too (a local peer is not looked at for keys). Anything else is closed with 1008 before the endpoint sees it.
- If the sessions file or `local.yaml` cannot be read for a moment, a local read goes on without an identity (the guard's dashboard keeps polling `/api/state`); a request that needs to know who is asking answers 503 `settings_busy`.
- D5 keeps spoken rules to the SayGuard PC. The server does not refuse `/api/asr` from the LAN (a session or a `write` key may send audio); the rule holds through the browser, which gives a page over plain HTTP on the LAN no microphone (the lead on #13, 11/16).

**What counts as local**

- "Local" means the TCP peer address (`scope["client"]`) is a loopback address. `serve` turns off uvicorn's proxy headers (section 1), so this is the real peer.
- It never means the Host header, `Origin` or `X-Forwarded-For`. LocalGuard accepts `Host: 127.0.0.1` from anyone.
- So put no proxy, port forward or tunnel in front of SayGuard on its PC (WSL's mirrored networking included): what they pass on arrives from a loopback address and counts as local.

**The PIN** is 6 to 12 digits. D5 is decided: #13's default (11/16), "six digits or more"; the upper bound of 12 is B5's own, and stays. `auth.PIN_DIGITS` holds the rule, and `app.js` has a fallback copy, `[6, 12]`. It is stored as a salted scrypt hash (n = 2^14, r = 8, p = 1, a 16-byte salt) in `pin.json` in the state folder. A PIN file that exists but cannot be read counts as a PIN that is set (503 `pin_damaged`), never as no PIN. Whoever can read `pin.json` can try every 6-digit PIN against it offline within hours, past the failed-PIN limits, so the state folder must be readable only by administrators and the account SayGuard runs as; the installer has to set its permissions so (C5).

**Failed PINs.** This replaces #32's single "5 failures lock 5 minutes".

- They are counted per client address. After 5 failures, that address is locked out for 5 minutes. Every loopback address counts as one ("local"): all of 127.0.0.0/8 is the same PC.
- A failure is forgotten after 15 minutes, and a correct PIN clears that address's count. The counts are kept in memory only, so restarting SayGuard clears them.
- A try that is still being checked counts until it ends, so parallel requests cannot get past the limits (429 `busy`).
- All LAN addresses together are capped as well. 20 failures within 10 minutes pause LAN logins for 10 minutes, so a machine that switches between many addresses gains nothing.
- Failures from LAN addresses never lock out local logins, so nobody on the LAN can lock the owner out at the host.

**A forgotten PIN** is reset only from an administrator prompt on the host (B5, including the subcommand in `__main__.py`):

```
python -m sayguard reset-pin --config <config> --work <SAYGUARD_WORK>
```

The installer adds a Start-menu shortcut, "Reset SayGuard PIN", that runs it elevated with the product's config and data folder (C5). Both arguments are required. Then the command always acts on the state folder the running SayGuard uses. If that state folder has neither `pin.json` nor `local.yaml` (a mistyped `--work`), it refuses (exit 2) before asking for anything or stopping the service.

1. It asks for the new PIN twice, at the console, and checks it against D5's rules. If the owner gives up here, nothing has changed.
2. It stops SayGuard:
   - if `--config` is the installed `product.yaml` and the `sayguard` service is running or starting, it stops the service and waits up to 2 minutes. If the service is stopping already, it sends no stop, changes nothing and exits 1, with the words of "1061, the service is stopping" below;
   - if the service does not stop, it changes nothing, says why and exits 1 (see "When the service does not stop" below);
   - if the service had stopped between that check and the stop (sc's exit code 1062), it goes on, step 4 does not start the service, and it says so. If the lock below is held, it refuses as the last bullet says and only says that the service had stopped and was not started (the holder may be the service started again, or a SayGuard by hand). Someone stopped it, or SayGuard exited (a crash, or a restart it asked for), and then the service's restart settings (section 1) may start it again on their own;
   - it then takes `serve.lock` in this state folder (section 2, Start-up) and keeps it until step 3 is done, so no SayGuard can start in between;
   - if the lock is held (a SayGuard started by hand, or the service started again in between), it refuses and asks for that one to be stopped first.
3. It deletes every stored session, sets `lan.enabled: false` through `update_local`, and writes the new PIN hash, in that order. This is allowed, because SayGuard is stopped. If a step fails, it says which steps were done; the old PIN is still the PIN until the last one.
4. It releases `serve.lock` and starts the service again if it stopped it, even when step 3 failed or the stop was interrupted, and says so if the service did not come back. A stop that failed is followed by a start too when the stop may still take effect (the table below); a stop that was never sent left the service as it was. When the stop was not seen to finish (1053, sc.exe with no answer, a code not listed, or a wait that ran out) and the service did not read as stopped just before the start, the stop may still arrive after that start, so once the service runs again it also says to check it a few minutes later. When the last query after the start gets no state, it says it cannot tell whether the service runs. When sc refuses the start at once (the service was removed, is disabled, access is denied, or sc.exe cannot be run), it says so without waiting after the start, unless the reading just before showed the service starting or running; a Ctrl+C during the start says the service may not run. A stop interrupted before sc answered counts as one that may have been sent and that sc did not confirm, so the service is started again, with that note, even if someone else stopped it at that moment. It does not start a service that had stopped, or was stopping, when its own stop was asked for (1062, and 1061 while the service is stopping or has stopped by now): someone stopped it, or SayGuard exited and the service's restart settings may start it again on their own. It says so.

**When the service does not stop.** `reset-pin` reads sc's exit code (the Windows error number), since sc's words are translated on a localized Windows. Only exit code 5 asks for `reset-pin` to be run from an administrator prompt.

| sc's exit code for the stop | What happened | What `reset-pin` says to do | Started again in step 4 |
|---|---|---|---|
| 5 | Not an administrator prompt; the stop was not sent | Run it from an administrator prompt | No |
| 1051 | Other running services depend on SayGuard; not sent | Stop those first (`sc.exe enumdepend sayguard` lists them) | No |
| 1052 | The service takes no stop request; not sent | — | No |
| 1060 | The service was removed after the check; not sent | Run it again | No, and nothing is waited for |
| 1061, the service is starting | Not sent | Run it again once the service runs | No |
| 1061, the service is stopping | Someone is stopping it, or SayGuard is restarting itself; not sent | Run it again in a minute; a service that is stopped then is left stopped | No: a stop under way is not undone |
| 1061, the service has stopped by now | Someone stopped it, or it exited and Windows may start it again; not sent | Run it again in a minute; a service that is stopped then is left stopped | No |
| 1061, anything else | Not sent | Run it again in a moment | No |
| sc.exe could not be run | Not sent | Run it again | No |
| sc.exe gave no answer in 60 s and was killed | The stop may still arrive | Once the service runs again: check it a few minutes later | Yes |
| 1053 | Sent; the service did not take it in 30 s and may still stop | Once the service runs again: check it a few minutes later | Yes |
| 0, still running or stopping when the 2-minute wait ran out, or no state in the last query | Sent | Once the service runs again: check it a few minutes later (it says whether the last query got a state) | Yes: the start is sent once the service no longer reads as stopping, or after 2 minutes; that wait and the one for the start share those 2 minutes, and a start sc took is always looked at once |
| any other | Not known | Once the service runs again: check it a few minutes later (it gives the code) | Yes |

The note to check the service a few minutes later is left out when the service read as stopped just before the start: the stop has finished then. sc.exe gets 60 s for the stop (30 s for every other call), since the service manager gives the service 30 s to take a stop before it answers 1053. For 1061 the service's state is read once more, after the failed stop, only to choose the words; whether the service is started again never depends on that reading.

It only stops the installed service. A SayGuard started by hand that still runs holds `serve.lock`, and then `reset-pin` refuses (exit 2). So does the installed service when sc.exe cannot be run, or gives no answer, at the first check: the service then reads as not running, so nothing is stopped, and the lock the service holds makes `reset-pin` refuse (exit 2) and ask for it to be stopped first. It lists the API keys that stay valid, since a reset does not revoke them.

This replaces B5's HTTP reset. There is no reset endpoint, so #32's check "a non-local reset request answers 403" becomes: without a login 401 `login_required` (the login check answers before the routes), with an API key 403 `session_required`, and once logged in 404. Because the new PIN is typed at the console first, there is no moment without a PIN for another process to use.

**Sessions**

- **Lifetime follows D5**, decided on 11/16 as #13's default: each device stays logged in for 30 days.
- **Sessions survive a restart.** B5 stores them in the state folder as hashes, so a LAN toggle does not log everyone out.
  - Changing the PIN ends every other session.
  - `reset-pin` ends all of them.
  - Logging in again from the same browser ends its previous session.
  - No session is valid while there is no `pin.json` at all.
  - Only the SHA-256 of each token is stored, in `sessions.json`.
- **The cookie** is named `sg_session_<port>`, with HttpOnly, SameSite=Strict and Path=/.
  - Browsers send cookies to every port of a host, so the name carries the port. Otherwise two instances on one PC would share a login.
  - It does not set Secure, because the dashboard runs over plain HTTP on the LAN.
  - That makes a long-lived cookie a bearer token on the LAN. D5 accepts this trade-off in exchange for not logging in every day.

**Other rules**

- The existing `LocalGuard` (`netguard.py`) stays in front of the middleware. It checks the host name and refuses cross-site writes.
- On 401 the dashboard shows the PIN prompt.

**Endpoints (B5, `sayguard/auth.py`).** On a config without `local_file` every one answers 409 `settings_off` to a local request; from the LAN, 403 `lan_off` comes first.

| Endpoint | Who | Reply |
|---|---|---|
| `GET /api/auth/status` | anyone who reaches the server | `{auth_required, has_pin, logged_in, local, pin_digits, lan: {enabled, active}}` |
| `POST /api/auth/setup {pin, old_pin}` | no PIN yet: a local request; a PIN set: a session plus the current PIN | `{ok}`. The first PIN also logs in (sets the cookie) and ends any session left from before; a change ends every other session, and it ends them before the new PIN is written. |
| `POST /api/auth/login {pin}` | anyone, within the failed-PIN limits | `{ok}` and the cookie; this browser's previous session ends |
| `POST /api/auth/logout` | anyone | `{ok}`; the cookie is cleared even when the session file cannot be written (then 503) |
| `GET /api/auth/keys` | a session | `[{id, name, scope, created}]`, never the hash |
| `POST /api/auth/keys {name, scope}` | a session | 201 `{id, name, scope, created, key}`; `key` is shown this once |
| `DELETE /api/auth/keys/{id}` | a session | `{ok}` |
| `POST /api/auth/lan {enabled}` | a session | `{enabled, restart_required, restarting}` (section 5) |

**Error codes of B5.** Owner-facing errors of `/api/auth` and of the login check are `{"code", "message"}` details (section 4, "Rules for endpoints"); `app.js` translates the code. These are not the status codes of section 6: `busy` here means "other PIN tries are still being checked", not "another process holds the chip".

| `code` | HTTP | When |
|---|---|---|
| `login_required` | 401 | The request needs a session (or a key) and has none. |
| `bad_key` | 401 | An `X-SayGuard-Key` that matches no key, or more than one such header, on any path but `/`, `/static/…` and `/favicon.ico`; refused locally too, on a config with a login (one without `local_file` checks no keys). |
| `wrong_pin` | 403 | The PIN, or the current PIN when changing it, is wrong; counted as a failed PIN. |
| `local_only` | 403 | The first PIN was sent from the LAN. |
| `key_scope` | 403 | A `read` key on a write or on a path outside its five. |
| `session_required` | 403 | An API key on `/api/auth/` paths that need a session, or on the documentation. Not on setup, which checks for itself: changing the PIN with a key answers 401 `login_required`. |
| `lan_off` | 403 | A LAN request on a config without `local_file`. |
| `bad_pin` | 400 | The new PIN breaks the rules (6 to 12 digits). A PIN over 64 characters is refused earlier, by the request check: 422. |
| `bad_name` | 400 | An API key name that is only spaces, or has a control or format character or a line or paragraph separator. An empty name, or one over 64 characters, is refused earlier, by the request check: 422. |
| `unknown_key` | 404 | Revoking a key that does not exist. |
| `no_pin` | 409 | Logging in, or turning LAN access on, while no PIN is set. |
| `too_many_keys` | 409 | There are 50 keys already. |
| `settings_off` | 409 | Any `/api/auth` endpoint on a config without `local_file` (section 2), to a local request; from the LAN, 403 `lan_off` comes first. |
| `too_large` | 413 | A login, logout or setup body over 4 KB, or a chunked one. |
| `busy` | 429 | Other PIN tries from this address (or the LAN) are still being checked; `Retry-After` 2. |
| `locked` | 429 | This address is locked out, or LAN logins are paused; `Retry-After` says how long. |
| `pin_damaged` | 503 | The PIN file cannot be read or parsed (also when another program holds it past the retries): no PIN matches until it reads again or `reset-pin`; never counted as a failed PIN, even when it becomes unreadable during the check. |
| `state_unwritable` | 503 | The PIN, session or settings file cannot be written; what failed did not change, and the message says what did. |
| `settings_busy` | 503 | The sessions file, `local.yaml` or the base config cannot be read right now (a login included); `Retry-After` 2. |
| `rebuilding` | 503 | The camera write gate (section 3) holds every write while a camera change is applied; `Retry-After` 2. |
| `starting` | 503 | A request that arrives before the app has its settings (only possible while it starts). |

### API keys (B5)

API keys are for other systems: peers (B14), the scripts and integrations that the REST documentation describes (B14), and scripts that test webhooks. The documentation page itself needs a session.

**Sending and format**

- Sent in the `X-SayGuard-Key: <key>` header. Never in a URL.
- The format is `sgk_<id>_<secret>`:
  - `<id>` is 8 lowercase hex characters.
  - `<secret>` is 32 random bytes in base64url, without padding. It can contain `_` and `-`, so split the key with `key.split("_", 2)`.
  - The key is shown once, when it is created.

**Scope.** Each key has one:

- `read`: only GET of `/api/state`, `/api/config`, `/api/events`, `/api/cameras` and `/api/rules`.
  - It covers no camera streams, snapshots or documentation.
  - A peer uses this scope, because its key crosses the LAN in clear text on every poll and must not open the cameras.
- `write`: whatever a logged-in user can do, except manage the PIN, the keys and LAN access. Those `/api/auth` endpoints need a session.

**Storage**

- Kept in `local.yaml` as `auth.api_keys: [{id, name, scope, sha256, created}]`.
  - `sha256` is the hex SHA-256 of the whole key, compared with `hmac.compare_digest`.
  - A random 256-bit key needs no slow hash. The PIN does, which is why the PIN uses scrypt.
- Keys are made only in the dashboard, and B5 reads them only from `local.yaml` (`read_local`), again whenever the file changes, so a revoked key fails on its very next request with 401.
- `auth.api_keys` in the base config is never used. When it holds anything but null or an empty list, mapping or string, SayGuard logs one warning at start saying so; it still starts. On a config with a login (one with `local_file`), such keys are refused (401 `bad_key`). A config without `local_file` checks no keys at all, and its warning says that instead.

## 5. LAN access: lan.enabled

```yaml
# local.yaml
lan:
  enabled: false
```

**"LAN access is on"** means SayGuard is bound to a non-loopback address right now (`network.lan` in `/api/state`). `lan.enabled` is only the saved wish, which takes effect at the next start.

**How serve picks the address to bind**

| `--host` | No PIN set | PIN set |
|---|---|---|
| `auto` (what the service uses) | Binds 127.0.0.1. If `lan.enabled` is true, it is ignored with a warning. | Binds 0.0.0.0 if `lan.enabled` is true, else 127.0.0.1. |
| A non-loopback address, such as `0.0.0.0` typed by hand | Refused: serve prints the reason and exits with code 2. | Binds that address. |
| A loopback address: `127.0.0.1` (or any 127.x), `::1`, `localhost` | Binds it. | Binds it. |

A PIN file that exists but cannot be read counts as no usable PIN here: a non-loopback address is refused (exit 2), and `auto` binds 127.0.0.1. `auto` never exits for a missing PIN, so the service does not restart in a loop. A config without `local_file` never has a PIN, so it never binds the LAN.

- `sayguard.auth.bind_host(requested: str, cfg: dict) -> str` makes this choice (B5). It reads `lan.enabled` through `effective(cfg)`. It returns the address to bind, or raises `sayguard.auth.HostRefused` (a `ValueError`) with the reason.
- `__main__.py` calls it (B5) before the pipeline opens any camera or the chip; on `HostRefused` it prints the reason and exits with 2. An empty `--host` counts as 0.0.0.0.
- `__main__.py` puts the address it binds on `app.state.bind_host`; `network.lan` in `/api/state` and the LAN switch read it.

**Restarting on request**

1. `__main__.py` runs uvicorn through `uvicorn.Server(uvicorn.Config(app, host=…, port=…, proxy_headers=False, timeout_graceful_shutdown=3))` and puts the server on `app.state.server` (C2).
2. `sayguard.runtime.request_restart(app)` sets `app.state.restart_requested`, and then sets the server's `should_exit` (the normal shutdown path).
3. The shutdown handler then runs, including `pipe.stop()`. After `server.run()` returns, the process-wide models close (section 9), which releases the chip.
4. `__main__.py` exits with 3 if a restart was requested. Never `os._exit`: leaving the chip open makes the device reset.
5. The wrapper counts exit code 3 as a failure (section 1), so a second restart within the hour waits 5 s and a third waits 30 s.

**Turning LAN access on** is only possible from a logged-in dashboard, with a usable PIN (409 `no_pin`, 503 `pin_damaged`).

1. B5 writes `lan.enabled: true`.
2. It replies `{"enabled": <bool>, "restart_required": <bool>, "restarting": <bool>}`.
   - `restart_required` is true only when the saved wish differs from the current binding.
   - `restarting` is true when a restart is required, `SAYGUARD_SERVICE=1`, and `app.state.server` is set. C2 sets it; until then `restarting` stays false under the service too.
3. Only when `restarting` is true does it call `request_restart(app)`, and the service wrapper starts SayGuard again (C2).
4. Otherwise the dashboard tells the user to restart SayGuard by hand. The wish applies when SayGuard starts with `--host auto`, as the service does.

**Turning it off** works the same way, and needs only a login: it does not check that the PIN is usable, because it is the safe direction.

**Other rules**

- Opening the dashboard from another device works by IP address. To use a host name instead, the name must be listed in `server.allowed_hosts`, or LocalGuard answers 421.
- On a Public network, the firewall rule does not apply (section 1), and `/api/state` reports it (section 7).
- The PIN rules and what LAN users may read without logging in follow D5, decided on 11/16 as #13's default (section 4).

## 6. Status codes

Every model component's `status()` returns at least the following (A3):

```python
{"ok": bool, "code": str, "error": str | None, "retry_in_s": int | None}
```

- It keeps the fields it already has.
- `ok` is true only for `ok` and `idle`.
- `error` and `holder` never hold a file path or a command line, because `/api/state` can be read over the LAN. `codes.scrub_paths()` cuts a path down to its file name; the log keeps the whole text.
- The codes are constants in `sayguard/codes.py`, together with the level of each one.
- Use the constants, not string literals.
- To add a code, add it to `codes.py` and to the code tables of `INTERFACES.md` and `INTERFACES.zh-TW.md` in one change. `tests/test_interfaces_doc.py` checks that the three match.

**What the levels mean**

- `ok`: nothing to do.
- `warning`: it should clear by itself; wait.
- `error`: someone has to act, by installing, plugging in, starting or replacing something.

**Optional components show at most `warning`.** The verifier, open vocabulary, speech and the language model are optional, because detection and alerts keep working without them. `codes.level(code, component)` applies this cap. C4 uses it, and builds the overall light with `codes.worst_level(...)`.

<!-- codes-table -->
| Code | Meaning | Typical cause | Retries by itself | Level |
|---|---|---|---|---|
| `ok` | Working | | – | `ok` |
| `idle` | Loads on first use and has not been needed yet | Speech or the language model before the first request | – | `ok` |
| `disabled` | Turned off in the configuration | `verifier.enabled: false`, open vocabulary switched off, or a detector that was closed on purpose (B4's `rebuild()` closes the old one before it builds the new) | – | `ok` |
| `loading` | Starting up or loading | A model is loading, whenever that happens: at start-up, or on its first request. Or the Hailo USB service is still loading the device: `HAILO_LIBUSB_FAILURE` from Python (`LIBUSB_ERROR_ACCESS` in hailortcli) within 120 s of start-up, or of the device coming back after `unplugged`. | Yes | `warning` |
| `no_runtime` | The software this backend needs is not installed | `import hailo_platform` fails because HailoRT or its wheel is missing. For the optional PC components (verifier, open vocabulary, speech): torch, clip, ultralytics, transformers or opencc is missing. The PC detector never shows this code: its constructor raises, and SayGuard does not start. | No | `error` |
| `no_driver` | HailoRT is installed, but the USB driver or the Hailo USB service is missing or stopped | `HAILO_DRIVER_NOT_INSTALLED`, `HAILO_INVALID_DRIVER_VERSION`, `HAILO_DRIVER_INVALID_RESPONSE` or `HAILO_DRIVER_INVALID_IOCTL`. None of them has been seen on the chip yet (the docstring of `chip_session.classify()` says so). | Yes, slowly | `error` |
| `unplugged` | No UGen300 found | `HAILO_OUT_OF_PHYSICAL_DEVICES` or `HAILO_DEVICE_NOT_CONNECTED`, when opening the device or during a run. There is no separate device scan: opening raises one of them when no device is there. | Yes | `error` |
| `busy` | Another process holds the chip | The ChipLock is held elsewhere. Or `HAILO_LIBUSB_FAILURE` outside the 120 s window above. | Yes | `warning` |
| `no_model` | A model file is missing | The HEF, probe or weights file is not there | No | `error` |
| `fault` | The chip stopped answering during a run | Several timeouts in a row, or an error during a run that names none of the other statuses (a run that fails with `HAILO_OUT_OF_PHYSICAL_DEVICES` is `unplugged`). The session reopens. | Yes | `warning` |
| `unreachable` | A model server does not answer | Ollama or hailo-ollama does not answer at `llm.base_url`. Rules can still be drafted without it, by the code-only parser. | Yes | `error` |
| `error` | Anything else | The message is in `error`. The docstring of `chip_session.classify()` says which chip errors land here (since A5, for every model on the chip); verifier, open vocabulary, and speech are classified by `codes.for_load_error()`. | Depends | `error` |
<!-- /codes-table -->

- An unknown code counts as `error` (`codes.level()`), so a typo never shows as healthy.
- **The 120 s window** applies only to the device-loading case. It is counted from start-up, or from the device coming back after `unplugged`.
  - The session counts from the first model attaching to it while it has none. So a rebuild starts the count again only when no other model (the language or speech model, say) stays attached.
  - After it, a `HAILO_LIBUSB_FAILURE` is reported as `busy`.
  - This replaces A3's mapping, which puts every `HAILO_LIBUSB_FAILURE` under `busy` and ties `loading` to `LIBUSB_ERROR_ACCESS` alone. Python only ever sees `HAILO_LIBUSB_FAILURE`.
- **Retrying needs a caller.** The detector tries to open the chip again each time `infer()` gets frames. With no new frame, the pipeline asks the chip detector once a second to retry an open that is due (`retry_while_idle()`), so a UGen300 plugged in after the service started is picked up even with no camera; while another process holds the chip, that idle retry waits `SLOW_REOPEN_EVERY_S` between tries. A `retry_in_s` of 0 means that the next use (the next frame, the next alert, the next idle retry) tries again. A `loading` that has run out its 120 s still turns into `busy` by itself. The verifier tries again on the next alarm, and speech on the next request.
- **`busy` adds `holder: {"since": float}`** when the ChipLock says when it was taken. The key is left out when nobody is known (a program that does not use the ChipLock) or when the lock does not record a valid timestamp. It leaves out the user name (`who`) and the other process's command line, because LAN users can read this.
- **`no_runtime` and `no_model` are permanent only for the chip detector and open vocabulary.** Once 120 s have passed since the last failure, the verifier tries again on the next alert whatever the code, and says so in `retry_in_s`. When `retry_in_s` is 0, it means it will try again on the next use; if nobody uses it, it will not try. Speech loads again on the next request (`retry_in_s` is `null`: there is no countdown).
- **C4 writes the words.** It turns each code into Chinese and English text and an action the owner can take. That text lives in `status.py` and `web/status.js`, not here. `loading` and `busy` apply only to the detector. Until C4 changes `web/app.js` (before it is changed to inspect `code`), the detector line of the old dashboard turns red for any status that has error text, `loading` and `busy` included. When open vocabulary is switched off in the configuration but a rule still asks for objects, it temporarily reports `disabled` with `error: "disabled in config"` (and `retry_in_s` `null`); when no rule asks for objects, `disabled` carries no error text.

## 7. What /api/state holds

**`sayguard/state.py` has `build_state(app) -> dict`**, which builds everything `/api/state` returns.

- This PR adds it, containing today's fields and `config_state`.
- `/api/state` returns it, and C4 calls the same function, so the two always agree.
- It blocks, so call it with `run_in_threadpool`.
- Each owner adds its own part there and tells b1, the file's owner:
  - A3: the `code` fields, plus the `llm` object, built from `pipe.llm` (and its `status()`);
  - A5: `chip`, from `get_session().status()`;
  - B4: `config_state.code: "loading"` during a rebuild, and the `needs_password` cameras;
  - B5: `network`;
  - B7: the camera fields and `system_24h`.

Existing fields stay, because the dashboard reads them. Fields are only ever added, never renamed. The values below are only examples.

```jsonc
{
  "detector_state": {"ok": true, "code": "ok", "error": null, "retry_in_s": null},   // A3 adds code
  "verifier": {"state": "ready", "code": "ok"},                                     // A3 adds code (other fields as today)
  "open_vocab": {"loaded": false, "code": "idle"},                                   // A3 adds code (other fields as today)
  "asr": {"state": "idle", "code": "idle"},                                           // A3 adds code; read from app.state.asr
  "llm": {"backend": "ollama", "online": true, "code": "ok"},                         // A3, A8; llm_online stays
  "chip": {                                                                          // A5 builds all of it
    "code": "ok",
    "owner": "self",        // who holds the ChipLock: "self" (this SayGuard), "other", "none" or "unknown"
    "holder": null,         // when owner is "other": {"since": 1794381843.0}
    "users": ["detector", "verifier"],   // models open on the chip in this process
    "active": ["detector"],              // models running on the chip right now
    "generating": false     // true while llm or asr is in active: detection can slow down (A11 reads it)
  },
  "config_state": {"code": "ok", "error": null},                                      // this PR; B4 adds "loading"
  "network": {"lan": false, "public_network": false},                                 // B5
  "cameras": {"cam01": {"fps": …, "online": true, "people": 2, "no_helmet": 0,
                        "reason": null, "offline_since": null,                       // B7 adds reason, offline_since
                        "local_copy": false}},                                       // B16
  "alerts_24h": {"total": 3, "confirmed": 1, "false_alarms": 0, "unchecked": 1, "not_applicable": 1},  // B7: violations only
  "system_24h": 2                                                                     // B7: system events, last 24 h
}
```

**`chip`**

- Who is using the chip is `chip.owner` together with `chip.active`.
- A5 computes `generating` from `active`, and A11 reads it. While it is true, C4 shows "AI is drafting a rule; detection is slower for a moment".
- When nothing in this process uses the chip (the PC backends), `chip.code` is `disabled`. `owner` still says whether another process holds the lock.
- On the shared machine, under `chip start` (`SAYGUARD_CHIP_HELD`), `tools/chip.py` holds the lock for the job. While no handle is attached (at start-up, or in the gap of a rebuild), `owner` then reads that lock as `other`, with the job's start time as `holder.since`, though the job is this SayGuard's own. While the chip is not open after a failed open or a fault (a code other than `busy` or `unplugged`), `owner` reads `other` too, with `holder` null. A SayGuard installed as a service never runs under `chip start`.

**`config_state`**

| `code` | When |
|---|---|
| `ok` | Normal. |
| `loading` | A rebuild is in progress, so a stopped pipeline is not shown as broken (B4). |
| `error` | `local.yaml` was unreadable and set aside, or a rebuild or the start-up fell back to the base config. `error` says which. It clears when a later build succeeds. |

**`network`** (B5)

- `lan`: LAN access is on (section 5).
- `public_network`: true when LAN access is on but the active network profile is Public, so the firewall rule does not apply.

**Camera `reason`** (B7, in `sources.py`; B4 adds `needs_password`) is one of:

- `connecting`: no frame yet, and not recorded offline (section 10);
- `lost`: frames stopped, reconnecting;
- `cannot_open`: wrong address or password, or the camera is off. A camera that is recorded offline before its first frame shows `cannot_open`, not `connecting`;
- `needs_password`: the stored password cannot be decrypted on this PC. Such a camera is not started (section 3);
- `null` while the camera is online. It is also `null` for a camera that is not online while its reader still delivers frames that the pipeline does not process; `detector_state` then says why.

**Camera `offline_since`** is the Unix time of the camera's open offline event (section 10), read from the events table. So it survives a rebuild and a restart. It is `null` while the camera is online, and also while a camera that has never been online is still `connecting`. It is also `null` early in an outage, before the offline event is recorded (section 10).

**Camera `local_copy`** (B16) is `true` while the camera plays its local copy (section 3). Its stream is still down then, so `online` stays `false` and `reason` and `offline_since` stay as they are. The dashboard shows the tile with a "Local footage" badge instead of the offline cover.

## 8. ChipSession

Only one process can open the UGen300 at a time (see `docs/UGEN300.md`). Inside SayGuard, every model that runs on the chip shares one VDevice through `sayguard/chip_session.py` (A5):

- the detector;
- the CLIP verifier (A10);
- YOLO-World (A14), on a PC with PyTorch only: the demo PC has none, so there it is not used;
- Qwen2.5 (A8) and Whisper (A9): D4 (decided 11/17) keeps them in the SayGuard process.

```python
from sayguard.chip_session import ChipRunError, ChipUnavailable, get_session

session = get_session(group_id)    # one per process; opens nothing yet. group_id: chip.group_id, or None

def build(vdevice):                # called on every (re)open; returns the model, never None
    model = vdevice.create_infer_model(hef_path)
    model.set_batch_size(8)
    model.output().set_format_type(FormatType.FLOAT32)
    return model, model.configure()

def release(built):                # called before the VDevice is released; never waits for another thread
    model, configured = built
    configured.__exit__(None, None, None)

handle = session.attach("detector", build, release)    # the first attach opens the chip

def infer(built):                  # runs inside the handle: "detector" is in chip.active meanwhile
    model, configured = built
    try:
        raw = run_checked(configured, frames)          # sketch: A1's run, which cannot swallow a chip error
    except Exception as e:
        raise ChipRunError(e) from e                   # this failure is the chip's
    return decode(raw)                                 # a decoding error is not the chip's: it passes through

try:
    result = handle.run(infer)     # a chip failure is reported only once infer's frame, and the model, are gone
except ChipUnavailable as e:       # e.code is a status code (section 6); e.retry_in_s; e.holder
    ...
except Exception as e:             # the error infer wrapped in ChipRunError (already reported), or decode's
    ...

handle.close()                     # the last close releases the models, the VDevice and the ChipLock
```

**`get_session(group_id=None)`** returns the session for this process. Creating it opens nothing.

- `group_id` is `chip.group_id` from the config; `make_detector` passes it.
- A group id given while the chip is closed (not opened yet, or released) is used at the next open. One given while the VDevice is open or being opened is ignored, with a warning, and not kept: it takes effect only when given again while the chip is closed (a rebuild with no other model attached, say), or after a restart.
- `None` means "no opinion": it never clears a group id given before.

**`session.attach(user, build, release) -> Handle`**

- `user` is one of `detector`, `verifier`, `open_vocab`, `llm` or `asr`. These names appear in `chip.users` and `chip.active`.
- The first attach takes the ChipLock and opens the VDevice, with `ROUND_ROBIN` scheduling and the group id.
- **A handle counts as a reference from the moment `attach` is called,** even while its `build` is still running. The session never releases the VDevice while any `build` runs. So a speech model that is still loading keeps the chip open across a rebuild.
- If the chip cannot be opened, `attach` still returns a handle, and the handle's runs raise `ChipUnavailable` until the chip opens. A missing chip never makes construction fail.

**`build(vdevice)` and `release(built)`**

- `build` creates the models and returns them. It must not return `None`: that reads as "not built", and counts as a failed build (`error`). `release` frees them.
- `release` is called with the session's lock held: it must not wait for another thread (the thread that generates a reply, say) that may need the session.
- To let go of the chip, the session releases in this order:
  1. calls `release` for every handle, then drops its own references to what `build` returned;
  2. runs `gc.collect()`;
  3. calls `vdevice.release()`;
  4. releases the ChipLock.
- Never call `shutdown()`.
- Callers must not keep what `build` returned, or any bindings, outside a run. A reference left behind keeps the model alive past `release`, and the device then resets when it is finally collected.

**`handle.run(fn, after_failed=None)`** is the way to run on the chip.

- It calls `fn(built)` inside the handle and returns what `fn` returns. It waits for the handle as long as another thread runs on it (no timeout).
- `fn` raises `ChipRunError(e)` for a failure that is the chip's. Anything else it raises, a parsing error say, passes through and is not reported.
- For a `ChipRunError`, `run` tells the session (`failed()`) only after `fn`'s frame is gone, with the error's traceback cleared, so no local variable keeps the model alive when the VDevice is released. Then it calls `after_failed(e)`, if given, and raises `e`, the original error.
- `ChipUnavailable` (the chip is not ready, or this model did not build) passes through.

**`handle.use(timeout_s=None)`** is the same thing as a context manager: it yields what `build` returned, or raises `ChipUnavailable(code, message, retry_in_s, holder)`.

- Use `run` instead where you can. Inside `with handle.use() as built:`, `built` and any error's traceback still hold the model, so a failure must not be reported from inside the `with` or from its `except` (see `failed()`).
- While inside it, the user is listed in `chip.active`.
- Different handles can be inside `use()` at once; HailoRT's scheduler shares the chip.
- **One handle runs one call at a time** (across threads; the same thread can enter it again). A second thread waits for the handle, up to `timeout_s` (forever when it is `None`), and then gets the built-in `TimeoutError`. That error means "busy", not a chip failure: never report it to `failed()`.
- After `close()`, `use()` and `run` raise `ChipUnavailable` with code `loading`, the message "closed" and `retry_in_s` 2. So an endpoint that still holds an old Runtime during a rebuild can answer 503 and have the client try again, rather than crash.
- Do not use another handle from inside `use()` (or `run`) while that handle's model is not built yet: its build, or the reopen that comes with it, may wait for the runs that are going, this one included (up to 5 s, after which the models are released under them). Take the models one after the other.

**`handle.failed(exc)`** tells the session that a run on the chip failed. `run` calls it; call it yourself only outside `use()`, after the frame that held the model is gone and with `exc.__traceback__` cleared (`chip_session.without_frames(exc)` does that). Errors that have nothing to do with the chip (a bad input, a parsing error, `use()`'s `TimeoutError`) are not reported here.

- Only HailoRT's `HailoRTTimeout` counts as a timeout, as in A1. The count is per handle; a run that goes through, a reopen or any other failure ends it.
- Three timeouts in a row (`MAX_TIMEOUTS`), or any other error, put the session in a fault state: its status is `fault`, or the code the error names (`unplugged`, `no_driver`, `busy`; section 6).
- In that state, the session:
  1. waits for runs still going, up to 5 s;
  2. releases everything, in the order above;
  3. reopens at the next run of any handle, at once, calling every handle's `build` again. If that open fails, the next try comes 3 s later (`REOPEN_EVERY_S`), 30 s later when the driver is missing, and, when HailoRT is not installed (`no_runtime`) or the HEF is missing (`no_model`), not until a model attaches again after every handle closed.
- A report about a VDevice that has been reopened since is ignored, so two handles that fail together cause one reopen.
- If one handle's `build` fails for a reason that is not the chip's, only that handle is marked and the others keep working: `no_model` and `no_runtime` stay until the chip is next reopened, and anything else (`error`, a HEF that HailoRT refuses, say) is tried again 3 s later. Unlike the detector before A5, such an `error` does not reopen the VDevice.
- A `build` that fails because of the chip (`unplugged`, `busy`, `loading`, `no_driver`) releases the VDevice, after waiting up to 5 s for the runs that are going, and the chip is opened again 3 s later. The reason is shown in the session's status, not the handle's.

**`handle.close()`** drops one reference.

- Calling it again is harmless.
- If a run of this handle is still going, `close()` waits for it, up to 5 s (`CLOSE_WAIT_S`); no new run of the handle starts meanwhile. If the run is still going after that, the handle is marked closed and the run releases it when it ends, so the model is never pulled away from a running job.
- When other handles stay, the model is freed only after the runs of the other models that are going have ended, up to 5 s (`CLOSE_WAIT_S`), and no run of any model starts meanwhile. On the UGen300, a model freed while another model's job was on the chip hung both (A10), so `Pipeline.stop()` never ended.
- When the last handle closes, the session releases everything at once, with no grace period. The next attach (a rebuild) opens the chip again at once.

**`handle.wait_ready(seconds)`** waits up to `seconds` for the chip and this handle's model, opening and building as they become due. It returns `False` at once for a closed handle, at process exit, or when the model or HailoRT is missing.

**Who closes what**

- **The pipeline's models** (the detector, and later the verifier and open vocabulary):
  - `Pipeline.stop()` closes them, so a rebuild closes them.
  - Each A task that moves one of them onto the chip adds that close, either in the component's own `close()`/`stop()` or in `Pipeline.stop()`. `pipeline.py` belongs to lead, so tell lead.
  - A component that attaches lazily from a thread of its own, such as the verifier's worker or open vocabulary's loader, waits for that thread in `stop()`. If an attach finishes after `stop()` began, the component closes that handle at once.
- **The language and speech models** belong to the process, not to a pipeline (section 9).
  - Their own modules close them once, at process exit, through `atexit`, which runs after uvicorn's shutdown and so after `pipe.stop()`.
  - Their `close()` also waits for a load or a reply still in progress.
  - While they stay open, a rebuild does not close the chip: the detector's handle closes, and the new detector attaches to the same VDevice.
- **At process exit** the session releases whatever is still open, as a last resort: it gives a run that is still going up to 5 s, then releases in the usual order. If its locks stay held for 10 s (`EXIT_WAIT_S`), it gives up and leaves the release to the end of the process. Every component still closes its own handle first.

**`session.status()`** returns the `chip` object from section 7. It never opens the chip, and never waits for an open or a build: they run under a lock of their own, and meanwhile it says `loading`. While models or the VDevice are being released under the session's lock, it waits only 0.25 s (`STATUS_WAIT_S`) and then answers with the last status it gave (`loading` if none), so `/api/state` is never held up by the USB device.

**Config**

```yaml
chip:
  group_id: null      # HailoRT VDevice group id
```

**Another process on the chip.** `docs/UGEN300.md` found that a second process cannot open the chip while the first one runs, even with the same group id. D4 (11/17) keeps the language and speech recognition models in the SayGuard process, so on the demo PC no other process uses the chip; hailo-ollama is not used there. If that ever changes, this section first gets the new rules for `group_id`, the ChipLock and `chip.owner`, and only then does the code change.

**Tests** use a fake `hailo_platform`, as A5's acceptance criteria say. `tests/conftest.py` resets the session before every test, and fails a test that leaves a handle open: every test that attaches closes what it attached.

## 9. Model backends

| Key | Values | Default when missing |
|---|---|---|
| `detector.backend` | `ultralytics` (PC) or `hailo` | Required |
| `verifier.backend` | `clip_probe`, `vlm`, or `clip_hailo` (A10, with `verifier.hef`) | `clip_probe`. An older config with a `vlm:` block that has `model:` gets `vlm`. |
| `open_vocab.backend` (A14) | `ultralytics` (PC, today) or `hailo` (A14 option a, with `open_vocab.hef`). If D4 leaves YOLO-World out, set `open_vocab.enabled: false`. Open vocabulary then cannot work, and neither can it on a machine without PyTorch; in both cases a rule that needs a new object (one the detector does not find itself) is refused with "this device does not support this object yet", when it is added and when it is switched back on, and the plain status says why. A machine without PyTorch keeps the setting as it is and reports `no_runtime` (permanent, never retried) once a rule asks for objects, and nothing before that; folders that an uninstall left behind do not count as PyTorch. A failed first load is sorted by its exception: an ImportError (a package is missing) is `no_runtime` too, permanent until SayGuard restarts or the pipeline is rebuilt (a camera change), and such rules are refused the same way. A missing file is `no_model` (permanent); anything else is `error`, retried about every 120 s. A PyTorch that is installed but whose DLLs cannot be loaded can end in any of the three on Windows, depending on where it fails: "DLL load failed while importing _C" is an ImportError, so `no_runtime` and refused; torch's own DLL loader raises an OSError for most error codes (126, 127), so `error`, and a FileNotFoundError only for codes 2 and 3, so `no_model`. In the `no_model` and `error` cases rules for new objects are not refused, since the device can be fixed, but the plain status says that they cannot fire until the load succeeds. | `ultralytics` |
| `llm.backend` (A8) | `ollama`: any Ollama-compatible HTTP server at `llm.base_url`, which can be Ollama on a PC (CPU) or hailo-ollama on the UGen300. `hailo`: HailoRT GenAI inside the SayGuard process, through ChipSession (A8, option a), with `llm.hef`. | `ollama` |
| `asr.backend` (A9) | `transformers`: Whisper through transformers and PyTorch (today, development only). `cpu`: faster-whisper (CTranslate2) on the CPU without PyTorch, with `asr.cpu_model` (a CTranslate2 Whisper folder, default `@work/models/faster-whisper-small`), `asr.compute_type` (default `int8`) and `asr.threads` (default 0, all cores). `hailo`: HailoRT GenAI speech-to-text through ChipSession, with `asr.hef` (default `@work/models/genai/Whisper-Small.hef`) and `asr.timeout_s` (default 30). Its API takes no prompt, so on `hailo` the `vocabulary` of `transcribe` is not used. `hailo_sensevoice`: SenseVoice-Small with its encoder on the UGen300 (ChipSession user `asr`) and the front end, CTC head and decoding in numpy on the host (`sayguard/sensevoice.py`), with `asr.sensevoice_dir` (default `@work/models/sensevoice`: `SenseVoiceSmall_encoder.hef`, `SenseVoiceSmall_host.npz`, `tokens.txt`, built by `hailo/build_sensevoice.py`) and `asr.timeout_s`. Its tokens are whole characters, so it never writes the U+FFFD that Whisper-Small on the chip writes for characters it splits into byte tokens; output is limited to Chinese, Latin letters, digits and punctuation, and an `auto` request heard as another language is decoded again as Mandarin. No prompt either. | `transformers` |

**`configs/product.yaml` (C5) sets every backend so that nothing needs PyTorch,** because the installer carries none (D4):

- `detector.backend: hailo`;
- `verifier.backend: clip_hailo` (A10), or `verifier.enabled: false`;
- `open_vocab.backend: hailo` (A14), or `open_vocab.enabled: false`;
- `asr.backend: hailo`, `hailo_sensevoice` or `cpu`;
- `llm.backend` as D4 decides.

The defaults in this table need PyTorch (`clip_probe`, `ultralytics`, `transformers`), so the product never relies on them.

HEF paths are written as `@work/models/…`.

```yaml
llm:
  backend: ollama
  base_url: "http://127.0.0.1:11434"
  model: "qwen2.5:1.5b"        # with hailo-ollama, A8 writes its model name here
  timeout_s: 60
asr:
  backend: cpu
  language: zh
```

**The rest of SayGuard reaches these two models only through two factories.**

- `sayguard.llm.make_llm(cfg)` (A8) returns an object with:
  - `available() -> bool`;
  - `chat(messages, fmt=None, temperature=0.2, max_tokens=512) -> str`;
  - `status() -> dict`;
  - `close()`.

  These are the same calls as today's `LLMClient`, plus `status()` and `close()`.
- `sayguard.asr.make_asr(cfg)` (A9) returns an object with:
  - `transcribe(data, filename, language, vocabulary=None) -> dict`, where `vocabulary` is the per-language prompt dict that `site_vocabulary(cfg)` builds today;
  - `status() -> dict`;
  - `close()`.

**One object per process**

- Both factories keep one object per process for the same settings, inside their own module, so a rebuild gets the same object back. A camera change therefore never reloads the language or speech model, and the chip stays open (section 8).
- Each module registers `atexit` to close its object once, at process exit (section 8).
- `Pipeline.stop()` never closes them, and neither does the cleanup after a failed build.

**Where they are called**

- **The language model.** `Pipeline.__init__` keeps building `self.llm`. A8 switches that line to `make_llm(cfg)`. `pipeline.py` belongs to lead, so tell lead. Everything else keeps using `pipe.llm`.
- **The speech model.** It lives in `app.state.asr` (this PR moved it there from a closure in `create_app`).
  - A9 switches the line in `server.py` that builds it to `make_asr(cfg)`, and passes `vocabulary=site_vocabulary(current cfg)` on each call. Tell b1.
  - Until then, see section 3 for what a rebuild does with it.

## 10. Events: kind, system events and subscribe

### kind (B7)

Every event has a `kind`:

- `violation`: a safety rule fired.
- `system`: something about SayGuard itself, such as a camera going offline.

Storage and counting:

- `kind` is a new column in `events`, defaulting to `violation`.
- On upgrade, rows whose `rule_id` starts with `system_` become `system`, and their `verified` is set to `null`. The PR #5 draft wrote them as verified. Their `extra` is not changed, so such old rows can hold two offline events in a row, a `reason` of `no_frames` or `stream_stopped`, and online events without `offline_s`. A camera whose last old camera event is an offline one counts as still offline after the upgrade: once it delivers, it gets one online event, whose `offline_s` can span days.
- `counts()` and `alerts_24h` count violations only.
- `/api/events` returns `kind` and `seq` on every row and accepts `?kind=violation|system`.
- The store also gains `system_count(t0, t1)`, `offline_since()` (section 7), and a `kind` argument on `recent()` and `between()`.
- The daily report lists system events in a section of their own.

### System events (B7)

- `rule_id` starts with `system_`.
  - The prefix is reserved: `POST /api/rules` refuses a rule whose id starts with it (422).
  - Rules loaded from `rules_file` or the config's `default_rules` are not checked (none of the shipped configs uses the prefix). A rule there whose id starts with it, edited by hand or saved before B7, has its events stored as system events: `alerts_24h` does not count them, the daily report and the dashboard show them as system events, a hard-hat check never records its verdict on them, and they keep no snapshot (the JPEG the pipeline already wrote stays on disk, where the retention purge never finds it).
- `rule_type` is the same name without the prefix.
- `verified` stays `null`. It is never `true`: a system event is not a confirmed violation.
- No snapshot.

| `rule_id` | When | `severity` | `extra` |
|---|---|---|---|
| `system_camera_offline` | A camera has delivered no frames for `streams.offline_after_s` (default 10 s); the details are under "When camera events are recorded" below. A demo video starting over is not offline. | `high` | `{"reason": "lost"}` or `{"reason": "cannot_open"}` |
| `system_camera_online` | The same camera is back: it has delivered frames steadily for 3 s (a camera that sends fewer frames than it reports: by default 30 s plus up to one frame interval, so at most about 40 s; details below). Only recorded after an offline event. | `low` | `{"offline_s": 42.0}` |

The offline event's `reason`:

- `lost`: the camera's reader has delivered frames since it started, then they stopped.
- `cannot_open`: the reader has not delivered a single frame since it started.

Further system events, such as the chip going away or the disk running low, take the same shape. Add them to this table first.

**Which cameras have an open offline event** is read from the events table: the last `system_camera_*` event of each camera. So the pairing survives a pipeline rebuild and a restart too.

- A camera still down does not get a second offline event.
- A camera that comes back gets its online event.
- `add()` checks both under the store's lock, so two pipelines that overlap during a rebuild never record one outage twice.
- The retention purge never deletes an offline event that is still open.
- A camera deleted while it is offline (B4) never gets its online event. Its offline event stays open, so the purge keeps it for good. The daily report lists such an outage as not back, without a duration.

### When camera events are recorded (B7)

- **Both camera events are dated when they are recorded** (`time.time()`), never back-dated. The reason: `web/alarm.js` looks back only 10 s for events stored late, so an event dated at the camera's last frame could be missed and never ring.
- **The offline event** comes at least `offline_after_s` after the camera's last frame.
  - A camera whose reader has not delivered a frame yet counts from when the reader's first open returned, failed or not. OpenCV opens one FFmpeg stream at a time per process, so a camera can wait in line behind cameras that cannot be reached.
  - A camera whose reader is still inside its first open is recorded 60 s after the reader started, or `offline_after_s` after it if that is longer. The 60 s is `FIRST_OPEN_LIMIT_S` in `sources.py`, fixed, not a setting.
  - A reader that reconnects waits in that line too, and a camera that cannot be reached holds it for up to 5 s per try. With several such cameras, a short outage of another camera can last past `offline_after_s` and be recorded. The camera dialog's connection test and NVR scan (B6) open streams with OpenCV in the same process too, a test for up to 8 s (`PROBE_TIMEOUT_S` in `cameras.py`) and a scan for up to 6 s per channel (`NVR_OPEN_TIMEOUT_S` in `cctv.py`), so a reader can wait behind them as well.
  - It never comes sooner than `offline_after_s` after the offline watch started. The watch starts again when SayGuard starts, after a pipeline rebuild (B4), and when the PC wakes from sleep (or the process stalled for more than about 2 s). So an outage that begins around such a moment is recorded later.
- **The online event** comes once the camera delivers frames again (newer than when its outage was found) steadily for 3 s, with no gap over 1 s (`RECOVER_AFTER_S` and `STEADY_GAP_S` in `sources.py`, fixed). The 3 s are the watch's: from its first look that found a new frame to a look at which the newest frame is at most 1 s old. So frames that keep coming for 3 s always pass, frames for less than 2 s never do, and in between it depends on when the watch looks. The watch looks every 0.5 s, so a gap of up to about 1.5 s can go unseen. A camera whose frames come back for less than 2 s at a time, each time after a gap of `offline_after_s` or longer, such as one that sends a second of frames every 11 s, stays one outage; if its gaps are shorter, the fallback below can record it back. One whose frames pass this test each time gets an offline and an online event for every gap of `offline_after_s` or longer that the watch sees (lead's decision on #84: each such gap is a real outage). The watch compares the time since the last frame with `offline_after_s` only when it looks, so a gap less than about 0.5 s longer than `offline_after_s` may not be recorded.
  - A camera slower than 2.5 fps (its reader's `native_fps`) may leave 2.5 frame periods between frames instead, and must deliver for the longer of 3 s and two frame periods more than that gap: 4.5 s at 1 fps, counted the same way, so frames for less than that time minus the gap never pass (two frame periods at 1 fps).
  - The rate is the one the stream reports, and the reader takes a stream that reports less than 1 fps or more than 120 fps for 10 fps. Some cameras send far fewer frames than they report (in the dark, or an HTTP MJPEG stream), and never pass this test.
  - For those there is a fallback: a camera is also back once frames newer than its outage have kept coming, never `offline_after_s` apart, for 3 × `offline_after_s` (30 s by default; its steady time above, if that is longer), counted from the first of those frames the watch saw (it looks every 0.5 s) to the newest, and the newest is younger than `offline_after_s`. The 3 is `RECOVER_FALLBACK_TIMES` in `sources.py`, fixed. So the online event comes that long after the first of those frames plus up to one frame interval, which is shorter than `offline_after_s`: at most about 40 s by default. A gap of `offline_after_s` restarts that count. The watch measures a gap while it is still open and also between the newest frames it saw on two of its looks, so it notices one that falls between two looks. Measured that way, a gap runs to the newest frame at the watch's next look, not the first frame after it, so it can come out up to about 0.5 s longer than it was (more if the watch was held up), and a camera whose gaps are just under `offline_after_s` can have its count restarted too. If that keeps happening and its frames never pass the steady test above, it stays one outage, and while it does, a new outage of that camera is not recorded and the alarm does not ring for it. The same goes for such a camera whose frames come back, each time after a gap of `offline_after_s` or longer, for less than the fallback's time and never pass the steady test (for example 20 s of frames 2 s apart, then 12 s without, over and over). A pipeline rebuild restarts the count as well. So a camera that sends a second of frames every 11 s still stays one outage. Without the fallback such a camera's outage never ended, and the store refused its later outages.
- **`offline_s`** is the online event's `ts` minus the offline event's `ts`. The store computes it, rounded to 0.1 s, and it is never negative.
  - So it is not the real time without frames: it is about `offline_after_s` shorter (more when the offline event came late), and about 3 s longer for the wait before the online event (for a camera that comes back by the fallback: by default 30 s plus up to one frame interval longer, so at most about 40 s).
  - Time while SayGuard was stopped or the PC slept counts in it.

### The store outlives a pipeline rebuild (B7)

- Within a process, `EventStore.shared(db_path, snapshots_dir)` returns the same object for the same database file, and `Pipeline` uses it.
- So subscriptions survive B4's pipeline rebuild, and a subscriber subscribes once, at startup.

### Change numbers (B7)

- Every change actually written gives the event a new `seq`: an `add()` that stores the event, and a `set_verified()` that changes a row. It is the database's previous `seq` plus one, taken inside the same lock and transaction as the write. So `seq` has no gaps.
- An `add()` the store refuses (it returns `False`: a second offline event, or an online event without one) and a `set_verified()` that changes no row (a system event, or an event already purged) take no `seq` and notify no subscriber. Every other `add()` returns `True`.
- `seq` is a new column. The event dict carries it.
- `store.changes_since(seq, limit=500)` returns the events whose last change came after `seq`, in `seq` order.
- So a subscriber that missed changes (because it was stopped, or its queue overflowed) can catch up exactly. That covers verdicts too, which an event's `ts` would miss.
- **How a subscriber notices a miss.** A subscriber that gets a `seq` more than one above the last it handled knows changes were dropped. It catches up with `changes_since(<last handled>)` before going on.

### subscribe (B7)

```python
unsubscribe = store.subscribe(callback)       # callback(event: dict, change: str)
```

- `event` is the row in the same shape as `/api/events` returns it, including `kind` and `seq`.
- `change` is one of:
  - `"added"`;
  - `"verified"`: the double-check verdict arrived through `set_verified`.

  So system events only ever come as `"added"`.
- **The verdict can be `true`, `false` or `null`.**
  - The verifier records `null` when it is off, when its queue is full, when the crop is unusable, or when the check fails.
  - Some hard-hat alerts get no verdict at all: those without a usable head crop, and those still queued when the verifier stops. That is why section 11 has a 30 s fallback.
- **`add()` and `set_verified()` never wait for a subscriber.**
  - The store calls subscribers on one thread of its own, in `seq` order, after the write is committed.
  - Its queue holds 1000 changes. When it is full, the oldest change is dropped with a warning. The subscriber sees the gap in `seq` and catches up (above).
- A subscriber that raises is logged and stays subscribed. Even so, a subscriber should pass the work to its own queue and return.
- `unsubscribe()` stops further calls. A call already under way when it returns may still finish after it.

## 11. Webhook payload

The webhook is part of C6. The sender uses HTTP POST with a UTF-8 JSON body (`Content-Type: application/json`).

**Outputs (C6, in `local.yaml` under `notify`)**

`configs/product.yaml` defines no outputs. Integrations saves them in `notify.outputs`.

- Each output has:
  - an `id`, a `name` and a `zones` list. Routing uses only the event's zone (`camera.zone` in the payload). An empty list matches every zone.
  - a `url`. SayGuard encrypts it and saves it as `url_enc` (section 3) because receivers often put a token in the path.
- **What the API returns.** `url_origin` (`scheme://host[:port]`, read-only), `has_url` and `needs_secret`. Never `url` itself.
- **Changing an output.** PATCH without `url` keeps it, and a new `url` replaces it. POST and PATCH accept only `name`, `url` and `zones`. Sending `url_origin` or `secret` returns HTTP 422.
- **Allowed URLs.** The URL must be `http://` or `https://`.
- **Logs** name an output by its id and never show its URL.
- **If its URL cannot be decrypted** on this PC, the output is paused. The API returns `needs_secret: true`, `has_url: false` and `url_origin: null` (section 3).
- Not in the demo build (0.1.0): storing an optional signing `secret` and returning `has_secret`. The design keeps the secret when the URL changes, never sends it to the receiver and pauses the output if the secret cannot be decrypted.
- **The test button** sends `{"output": "<id>"}` to `POST /api/notify/test`. The endpoint accepts only the saved output id and makes one delivery attempt.

**Headers**

| Header | Value |
|---|---|
| `User-Agent` | `SayGuard/<version>` |
| `X-SayGuard-Event` | `alert`, `system` or `test` |
| `X-SayGuard-Delivery` | A UUID per send. It stays the same on every retry of that send, so the receiver can drop duplicates. |
| `X-SayGuard-Timestamp` | When this attempt was sent, in whole Unix seconds (an integer). |
| `X-SayGuard-Signature` | Not in the demo build (0.1.0): signing outgoing requests. The design sends `sha256=<hex>` only for an output with a signing secret. The hex value is the HMAC-SHA256 of `<timestamp>.<delivery>.<raw body>` using that secret. The timestamp is an integer and the delivery id a UUID, so the string splits only one way. |

**Checking a signed call (design).** A receiver:

- rejects a timestamp more than 300 s old or more than 60 s in the future;
- keeps the delivery ids it has seen for at least 400 s.

Then a captured call can neither be replayed later nor be resent under a new delivery id.

Not in the demo build (0.1.0): rejecting calls that fail signature or timestamp checks and guaranteeing 400 s of delivery-id retention. `tools/demo/webhook_receiver.py` records `unsigned` by default. With `--secret`, it checks the HMAC and timestamp. If either check fails on a new delivery with a valid JSON object, it still displays the alert as `bad` and returns HTTP 200. In either mode it drops repeats using the last 2000 distinct delivery ids in memory.

**Body (version 1)**

```json
{
  "version": 1,
  "type": "alert",
  "id": "3f9c2a1b7d4e",
  "time": "2026-11-11T15:24:03+08:00",
  "ts": 1794381843.0,
  "kind": "violation",
  "severity": "high",
  "camera": {"id": "cam01", "name": "Gate", "zone": "zone_a", "zone_name": {"zh": "A 區", "en": "Zone A"}},
  "rule": {"id": "5b0e9c2a", "name": "Hard hats at the gate", "type": "no_helmet"},
  "message": "…",
  "verified": true,
  "host": {"name": "Demo Plant", "url": null},
  "snapshot_url": null,
  "extra": {}
}
```

**Fields**

- **`type`** is one of:
  - `alert`: a violation;
  - `system`: a system event;
  - `test`: sent by the test button. Its fields hold sample values, and its `id` starts with `test_`.
- **Time** comes twice: `time` is local time with its offset, and `ts` is Unix seconds. For a system event it is when the event was recorded, not the camera's last frame (section 10).
- **`message`** is the event's message as stored.
- **`extra`** is the event's `extra` as stored. For system events it follows the table in section 10: an offline event carries `reason`, an online event `offline_s`.
- **`host.name`** is the config's `site_name`.
- **`host.url` and `snapshot_url`** are always `null`, even with LAN access on and a saved snapshot.
  - Not in the demo build (0.1.0): generating these links only while LAN access is on (section 5). The design uses `server.public_url` if set, otherwise the local IPv4 address of the connection to that receiver.
  - Under that design, `snapshot_url` stays `null` for an event without a snapshot. No system event has one.
  - For requests to SayGuard, LocalGuard accepts IP addresses, `localhost` and host names in `server.allowed_hosts`.
  - Opening the snapshot follows D5's rule for reading from the LAN.

**When to send**

- **Hard-hat alerts** (`rule.type` `no_helmet`) are double-checked. Wait for the verdict, which arrives as `change == "verified"`:
  - `true`: send it.
  - `false`: a false alarm; do not send it.
  - `null`: the verifier could not decide. Send it at once with `verified: null`.
  - No verdict at all within 30 s: send it with `verified: null`.
  - After that send, a late `true` or `null` for an alert the sender still tracks goes out with a new delivery id and the same event `id`. Receivers update the alert by `id`.
  - Not in the demo build (0.1.0): sending a correction for a late `false`. If it received the earlier alert, the demo receiver keeps `verified: null` and displays `not checked`.
- **Other rule types and system events** are sent on `"added"`, with `verified: null`.
- **Camera events do not always come in pairs.** A receiver can get an online event with no offline event before it (for example, the offline notification exhausted its retries), and an offline event that is never followed by an online one (the camera was deleted while offline, section 10).

**Delivery**

- Any 2xx counts as delivered.
- Time out after 5 s. Do not follow redirects.
- Alerts and system events get one attempt plus up to three retries, waiting 1, 2 and 4 s before successive retries.
- Each output has its own in-memory queue of up to 200 waiting sends. When full, it drops the oldest waiting send. If all four attempts fail, the worker drops that send and clears the queue for that output.
- Not in the demo build (0.1.0): continuing back-off up to 60 s, keeping up to 1000 undelivered alerts per output for up to 24 h (oldest dropped first), and replaying them in order when the receiver returns.
- Receivers must accept duplicates, and `X-SayGuard-Delivery` tells them apart.

**Surviving a restart.** Not in the demo build (0.1.0): the SQLite outbox and recovery procedure below. The notifier subscribes only to live changes. Its input queue holds 1000 changes and drops the incoming change when full. Queued sends and pending verdicts are lost on restart. The notifier never saves a `seq` or calls `store.changes_since` to catch up. Stopping the worker does not wait for retries.

- The planned outbox in the state folder (section 2) holds:
  - undelivered sends, by output id; the URL and secrets stay in `local.yaml`;
  - hard-hat alerts still waiting for a verdict, with their 30 s deadline;
  - the last `seq` C6 handled (section 10).
- At start-up the design calls for subscribing first, then reading `store.changes_since(<that seq>)` to catch up on added events and verdicts. It skips subscribed changes whose `seq` it has already handled.
- The aim is to recover changes committed just before a restart (a LAN toggle, an upgrade or a crash) and to fill gaps in `seq` when a subscriber queue overflows. `changes_since` returns only the latest row for each changed event (section 10).

**Changing the payload.** Version 1 may gain new fields. Removing or renaming a field makes it version 2.

## 12. Dashboard scripts

**One file per package**

- Each package's front end is its own file in `web/`, such as `status.js` or `integrations.js`.
- It is loaded by one line in `index.html`, `<script src="/static/status.js" defer></script>`, plus a `<link>` line if it has its own `.css`.

**Each script keeps to its own elements**

- Its ids and CSS classes start with its own prefix: `st-` for the status page, `ig-` for integrations, and so on.
- It builds its panel inside a container it creates.

**Shared helpers.** b1, together with B5 and B13, puts these in `app.js` as `window.SayGuard`:

| Helper | What it does |
|---|---|
| `api(path, opts)` | Sends cookies, parses JSON and throws on errors. The error has `status`, `code` (the `code` of an object `detail`, otherwise `null`) and `detail` (the text `errDetail` shows). On 401 it opens the PIN prompt. |
| `lang()` | Returns `"zh"` or `"en"`. |
| `onLang(fn)` | Calls `fn` when the language changes. |
| `onState(fn)` | Hands every `/api/state` poll result to `fn`, so no script polls `/api/state` on its own. |

Until these exist:

- read the language from `document.documentElement.lang`, which `app.js` sets to `zh-Hant-TW` or `en`;
- call `fetch` with `credentials: "same-origin"`.

**Putting server data on the page**

- Use `textContent`, or HTML built only from escaped text (as `app.js`'s report renderer does). Never `innerHTML` with raw server data.
- A link built from server data, such as a peer's URL, is used only if its scheme is `http:` or `https:` (check it with `new URL(…)`). The server checks the same thing when such a URL is saved (B14 for peers, C6 for webhook outputs).

**No external libraries or CDNs.** The product runs offline. This includes FastAPI's documentation pages (B14):

- `/api/docs` serves a copy of Swagger UI from `/static`, or the product turns it off;
- the OpenAPI JSON moves to `/api/openapi.json`;
- `/redoc` is turned off (`redoc_url=None`);
- all of them need a session, except on a config without `local_file`.
