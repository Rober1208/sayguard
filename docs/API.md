# SayGuard REST API

The SayGuard dashboard talks to SayGuard over a small HTTP API, and other systems can use the same API. An ERP or a
building-management system can read alerts and camera status, and a script can add a safety rule. SayGuard can also
push every alert to another system as a webhook (section 4).

This page covers what another system needs:

1. [Where SayGuard answers](#1-where-sayguard-answers)
2. [Access: local, LAN, PIN and API keys](#2-access-local-lan-pin-and-api-keys)
3. [Endpoints](#3-endpoints)
4. [Webhook](#4-webhook)
5. [Examples for Windows](#5-examples-for-windows)

Requests and responses are JSON unless noted. Times are Unix seconds (`ts`). Field names are snake_case. New fields
may be added to a response; existing ones are not renamed or removed.

## 1. Where SayGuard answers

- On the SayGuard PC itself: `http://127.0.0.1:8000`. The installed service listens on port 8000. A SayGuard
  started by hand uses `--port` (default 8000).
- From another computer: `http://<lan-ip>:8000`, once LAN access is on (section 2.2).
- **Use an IP address**, or `localhost` on the PC itself. A host name in the URL is refused with 421
  (`host not allowed`) unless the configuration lists it under `server.allowed_hosts`. This stops a web page from
  reaching SayGuard through a DNS name that points at it.
- There is no HTTPS. API keys and login cookies cross the network in clear text, so use SayGuard on a network you
  trust.

## 2. Access: local, LAN, PIN and API keys

### 2.1 Who may do what

Only a configuration that saves settings (one that sets `local_file`, such as the installed `product.yaml` or
`configs/dev_local.yaml`) has a login. On such a configuration:

| Request | From the SayGuard PC | From the LAN |
|---|---|---|
| `GET` of `/api/state`, `/api/config`, `/api/events`, `/api/cameras`, `/api/rules` | Open: no key needed | A `read` key, a `write` key, or a dashboard login |
| Other reads: snapshots, camera streams, `/api/notify`, … | Open | A `write` key or a dashboard login (a `read` key gets 403) |
| Writes: `POST`, `PUT`, `PATCH`, `DELETE` | A `write` key or a dashboard login | A `write` key or a dashboard login |
| `/api/auth/…`: the PIN, API keys and the LAN switch | A dashboard login only | A dashboard login only |
| `/api/docs` and the OpenAPI JSON | A dashboard login only | A dashboard login only |

- "From the SayGuard PC" means the connection comes from a loopback address (`127.0.0.1`, `::1`). No header changes
  that. Do not put a proxy, port forward or tunnel in front of SayGuard on its PC: what it passes on would arrive
  from a loopback address and count as local.
- `GET /api/auth/status`, logging in and logging out are open to anyone who reaches SayGuard. So are `/` and
  `/static/…`, so that the dashboard can ask for the PIN.
- A configuration without `local_file` (such as `configs/site.yaml` or `configs/warehouse.yaml`) has no login. It
  answers only on the PC itself, where every request is allowed and API keys are not checked. A request from the LAN
  gets 403 `lan_off`.

### 2.2 Turning LAN access on

SayGuard answers only on its own PC until LAN access is turned on. LAN access needs a PIN of 6 to 12 digits.

- **The installed service:** on the SayGuard PC, log in to the dashboard and open **PIN & access**. Click
  **Turn LAN access on**. This saves `lan.enabled: true` in `local.yaml`, and the service restarts by itself. The
  service starts with `--host auto`, which listens on every address (`0.0.0.0`) when `lan.enabled` is true and a PIN
  is set, and on `127.0.0.1` otherwise.
- **SayGuard started by hand** (development): set the PIN first, in the dashboard's setup wizard on the PC. Then start
  SayGuard on an address of the PC:

  ```
  python -m sayguard serve --config configs/dev_local.yaml --host <lan-ip>
  ```

  `--host 0.0.0.0` listens on every address. Without a usable PIN, `serve` refuses any address but a loopback one and
  exits with code 2. A configuration without `local_file` never listens on the LAN.
- **Firewall:** the installer adds one inbound rule for the SayGuard service: TCP port 8000, from the local subnet, on
  Private and Domain networks. On a Public network that rule does not apply, and `network.public_network` in
  `/api/state` is true. A SayGuard started by hand is not covered by that rule. SayGuard itself never changes the
  firewall.
- **To check**, call `GET /api/auth/status` (example 5.1): `lan.active` is true while SayGuard listens on the LAN,
  and `local` says whether SayGuard counts your request as local.

### 2.3 API keys

**Making a key.** On the SayGuard PC, log in to the dashboard, open **PIN & access** and go to
**API keys for other systems**. Give the key a name, choose **Read only** or **Read and write**, and click
**Create key**. The key is shown once: copy it then. A script can do the same with a dashboard login (example 5.2).

**Sending a key.** Put it in the `X-SayGuard-Key` header, never in the URL:

```
X-SayGuard-Key: sgk_<id>_<secret>
```

`<id>` is 8 hex characters; `<secret>` is 43 characters of base64url and can contain `_` and `-`.

| Scope | May do |
|---|---|
| `read` | `GET` of `/api/state`, `/api/config`, `/api/events`, `/api/cameras` and `/api/rules`. No snapshots, camera streams or documentation. |
| `write` | Everything a logged-in dashboard user can do, except managing the PIN, the API keys and LAN access. |

**Revoking a key.** Click **Revoke** next to it, or call `DELETE /api/auth/keys/<id>` with a dashboard login
(example 5.8). Its next request gets 401 `bad_key`. Changing or resetting the PIN does not revoke API keys.

There can be up to 50 keys. SayGuard keeps only a SHA-256 hash of each key, in `local.yaml`.

### 2.4 When access is refused

Most refusals have the body `{"detail": {"code": "<code>", "message": "<plain English>"}}`.

| HTTP | `code` | When |
|---|---|---|
| 401 | `login_required` | The request needs a key or a login and has neither: any read from the LAN without a key, and any write without a key, from the PC too. |
| 401 | `bad_key` | The `X-SayGuard-Key` header matches no key (a typo, or a revoked key), or is sent twice. Refused on the PC too. |
| 403 | `key_scope` | A `read` key on a write, or on a read outside its five paths (from the LAN). |
| 403 | `session_required` | An API key on `/api/auth/…` (the PIN, keys, LAN switch) or on `/api/docs`: these need a dashboard login. |
| 403 | `lan_off` | A request from the LAN to a configuration without `local_file`, which has no login. |
| 403 | — | Plain text `cross-site request refused`: a write that a browser sent from another web site. Scripts that send no `Origin` header are not affected. |
| 421 | — | Plain text `host not allowed`: a host name in the URL (section 1). |
| 409 | `settings_off` | A write of a saved setting on a configuration without `local_file`. |
| 503 | `rebuilding`, `settings_busy`, `starting` | Busy for a moment (a camera change is being applied, a settings file is held by another program, SayGuard is starting). Try again after `Retry-After` seconds. |

A request body that fails validation gets 422 with `{"detail": [{"type", "loc", "msg"}]}`; it never echoes the
value back. A rule that cannot be activated gets 422 with a text `detail` that says why (section 3.4).

### 2.5 The interactive documentation

`/api/docs` is FastAPI's interactive page for every endpoint. It needs a dashboard login, also on the PC itself; an
API key gets 403 `session_required`. The OpenAPI description is at `/openapi.json` with the same rule. The page loads
its script from a CDN, so it stays blank on a PC without Internet access. This document does not need it.

## 3. Endpoints

These are the endpoints another system is most likely to use. The access rules are in section 2.1.

### 3.1 `GET /api/state`: live status

What the dashboard polls every few seconds. The fields another system needs:

| Field | Meaning |
|---|---|
| `cameras` | `{"<camera id>": {"online", "fps", "people", "no_helmet", "reason", "offline_since"}}`. `reason` is why a camera has no picture (`connecting`, `lost`, `cannot_open`, `needs_password`), `null` while it is online. `offline_since` is the Unix time it went offline, or `null`. |
| `alerts_24h` | Safety alerts of the last 24 hours: `{"total", "confirmed", "false_alarms", "unchecked", "not_applicable"}`. Only hard-hat alerts are double-checked; the other rule types count as `not_applicable`. |
| `system_24h` | System events (cameras going offline and coming back) of the last 24 hours. |
| `events_version`, `rules_version` | Change whenever an event is added, double-checked or deleted by the retention clean-up, or a rule changes. Read `/api/events` or `/api/rules` again when they differ from the last value. They can start over when SayGuard restarts (and `rules_version` when a camera change is applied), so compare for "different", not "greater". |
| `boot` | Changes when SayGuard restarts. |
| `config_id` | Changes when the cameras, their names or the zones change: read `/api/config` again then. |
| `network` | `{"lan", "public_network"}`: LAN access is on, and whether a Public network profile blocks it (section 2.2). |
| `notify` | Each webhook output and its last result (section 4.1). |
| `time` | The PC's clock, Unix seconds. |

It also holds the status of the detector, the double-check, the speech and language models and the chip
(`detector_state`, `verifier`, `asr`, `llm`, `chip`, …), which the dashboard and the status page show. A warehouse
configuration adds `site`.

### 3.2 `GET /api/events`: alerts and system events

```
GET /api/events?limit=50&since=<unix seconds>&kind=violation|system
```

- Newest first. `limit` is 1 to 500 (default 50). `since` keeps events with `ts` at or after it. `kind` keeps one
  kind: `violation` (a safety rule fired) or `system` (something about SayGuard itself, such as a camera going
  offline).
- Each event:

| Field | Meaning |
|---|---|
| `id` | The event id. |
| `ts` | When it happened. |
| `kind` | `violation` or `system`. |
| `cam_id`, `cam_name`, `zone` | The camera and its zone key (`zones` in `/api/config` gives the zone's names). |
| `rule_id`, `rule_name`, `rule_type` | The rule that fired. A system event has a `rule_id` starting with `system_`: `system_camera_offline` or `system_camera_online`. Its `rule_name` and `message` are always in Chinese (such as `攝影機斷線`), so a program should read `rule_id` and `extra` instead. |
| `severity` | `low`, `medium` or `high`. |
| `message` | The rule's message. |
| `verified` | The double-check of a hard-hat alert: `true` (confirmed), `false` (a false alarm), `null` (not checked, or not checked yet). Always `null` for other rule types and system events. |
| `verify_note` | What the double-check said; empty when there is nothing. |
| `track_id`, `box` | The tracked person and the box `[x1, y1, x2, y2]` in the camera picture, or `null`. |
| `extra` | More details. A camera offline event has `{"reason": "lost"}` (it had a picture) or `{"reason": "cannot_open"}` (it never had one), an online event `{"offline_s": <seconds>}`. |
| `snapshot` | Internal: the picture's file on the SayGuard PC, or `null`. Use the snapshot endpoint below instead. |
| `seq` | A change number: it grows with every event added and every double-check verdict. |

`GET /api/events/<id>/snapshot` returns the alert's picture as a JPEG, with faces blurred when the configuration
blurs them. From the LAN it needs a `write` key or a dashboard login; a `read` key gets 403. A system event has no
picture (404).

### 3.3 `GET /api/cameras`: the saved cameras

A list of the cameras as saved, never their passwords:

```json
[{"id": "cam01", "name": "Scaffold", "zone": "zone_a", "brand": "hikvision", "ip": "<camera-ip>", "port": 554,
  "channel": 1, "stream": "sub", "user": "<camera-user>", "source": null, "has_password": true,
  "needs_password": false}]
```

- `brand` is a camera brand template (`hikvision`, `dahua`, …) or `custom`. A `custom` camera has its stream
  address in `source` and an empty `ip`.
- `needs_password`: the stored password cannot be decrypted on this PC. The camera is not started until its password
  is typed again.
- Whether a camera is online is in `/api/state` (`cameras`).

With a `write` key, `POST /api/cameras` adds a camera (example 5.7) and `DELETE /api/cameras/<id>` removes it.
`PATCH /api/cameras/<id>` changes fields. Without `password` the stored one is kept, except that a new `ip`, `port`,
`brand` or `source` sent without `password` clears it. Each change restarts the camera pipeline for a few seconds;
meanwhile other writes get 503 `rebuilding`.

### 3.4 Rules

| Request | Body | Answer |
|---|---|---|
| `GET /api/rules` | — | The active rules. |
| `POST /api/rules/parse` | `{"text": "<a rule in Chinese or English>"}` | A draft, not activated: `{"ok", "rule", "parser", "notes", "problems", "time_problems", "ms"}`. `problems` lists what is missing or not supported on this PC. `parser` is `llm+check` (the language model read it), `rules` (the built-in parser, which reads simpler sentences, read it) or `failed`. |
| `POST /api/rules` | `{"rule": {…}}` | Activates the rule and returns it. 422 when it is incomplete, its type or object is not supported on this PC, or no camera is in its scope. |
| `PATCH /api/rules/<id>` | `enabled` (true or false), `sensitivity` (`low`, `medium` or `high`), or both | The changed rule. |
| `DELETE /api/rules/<id>` | — | `{"ok": true}`. |

The writes need a `write` key. A rule:

| Field | Meaning |
|---|---|
| `id` | Made by SayGuard when not given. An id starting with `system_` is refused. |
| `name`, `message` | Shown on the dashboard and sent with the alert. |
| `type` | `no_helmet`, `person_present`, `person_count_over`, `object_present` or `object_near_person`. |
| `cameras` | Camera ids, or `["*"]` for every camera (the default). |
| `zones`, `zones_exclude` | Zone keys to watch or to leave out; `[]` means no zone filter. |
| `object` | For `object_*` rules: the object's English class name, such as `forklift`. |
| `threshold` | People for `person_count_over`; metres for `object_near_person`. |
| `time_window` | `{"start": "HH:MM", "end": "HH:MM"}`, or `null` for all day. `end` may be earlier than `start` for a night window. |
| `min_duration_s` | How long the situation must last before the alert (default 2). |
| `cooldown_s` | The least time before the rule alerts again for the same person on the same camera (default 30). |
| `severity` | `low`, `medium` (the default) or `high`. |
| `sensitivity` | `low`, `medium` (the default) or `high`. Changing it with `PATCH` rescales `min_duration_s`. |
| `enabled` | `true` by default. |

### 3.5 `GET /api/config`: site, cameras and zones

`{"site_name", "site", "cameras", "zones", "models", "fps_target", "privacy", "examples", "config_id",
"saves_settings", …}`.

- `cameras` is `[{"id", "name", "zone"}]`, and `zones` maps each zone key to its names:
  `{"zone_a": {"en": "Zone A", "zh": "A區"}}`.
- `site` is `null` except in warehouse mode, where it describes the floor plan.
- `saves_settings` is false on a configuration without `local_file`.

### 3.6 `GET /api/auth/status`: how SayGuard sees this request

Open to anyone: `{"auth_required", "has_pin", "logged_in", "local", "pin_digits", "lan": {"enabled", "active"}}`.
`local` is whether this request counts as local; `lan.enabled` is the saved LAN switch and `lan.active` whether
SayGuard listens on the LAN right now.

## 4. Webhook

SayGuard can send each alert, as soon as it happens, to other systems: an HTTP `POST` with a JSON body to a URL that
you choose. This section describes what this version does.

### 4.1 Setting up an output

- In the dashboard, open **Integrations** and add an output: a name, the receiver's URL and, if you like, the zones
  it receives. **Test** sends a test alert at once.
- Or, with a `write` key:

| Request | Body | Answer |
|---|---|---|
| `GET /api/notify` | — | `{"outputs": [...], "saves_settings"}`. Each output: `{"id", "name", "zones", "url_origin", "has_url", "needs_secret", "sent", "failed", "last_result", "last_error", "last_ok_at", "last_error_at"}`. |
| `POST /api/notify/outputs` | `{"name", "url", "zones"}` | 201 and the output. |
| `PATCH /api/notify/outputs/<id>` | any of `name`, `url`, `zones` | The output. |
| `DELETE /api/notify/outputs/<id>` | — | 204. |
| `POST /api/notify/test` | `{"output": "<id>"}` | Sends one test alert to that output now, with no retries: `{"ok", "error"}`. `error` is `null`, `timeout`, `HTTP <status>`, `needs_secret`, or the name of a connection error. |

- `url` must be `http://` or `https://`. SayGuard stores it encrypted with Windows DPAPI and never returns it: the
  API shows only `url_origin` (`scheme://host:port`). An output whose URL cannot be decrypted on this PC (a
  `local.yaml` copied from another PC) is paused, with `needs_secret: true`.
- `zones` is a list of zone keys (from `/api/config`); empty or left out means every zone. An unknown zone key gets
  422 `invalid_output`.
- There can be up to 8 outputs.

### 4.2 What is sent

Headers:

| Header | Value |
|---|---|
| `Content-Type` | `application/json` (UTF-8) |
| `User-Agent` | `SayGuard/<version>` |
| `X-SayGuard-Event` | `alert`, `system` or `test` |
| `X-SayGuard-Delivery` | A UUID for this send. It stays the same on every retry of the send, so the receiver can drop duplicates. |
| `X-SayGuard-Timestamp` | When this try was sent, in whole Unix seconds. |

Body (version 1):

```json
{
  "version": 1,
  "type": "alert",
  "id": "3f9c2a1b7d4e",
  "time": "2026-11-11T15:24:03+08:00",
  "ts": 1794381843.0,
  "kind": "violation",
  "severity": "high",
  "camera": {"id": "cam01", "name": "Scaffold", "zone": "zone_a", "zone_name": {"zh": "A區", "en": "Zone A"}},
  "rule": {"id": "5b0e9c2a", "name": "Hard hat required on site", "type": "no_helmet"},
  "message": "Person without a hard hat",
  "verified": true,
  "host": {"name": "<site name>", "url": null},
  "snapshot_url": null,
  "extra": {}
}
```

- `type` is `alert` for a safety alert, `system` for a system event (a camera going offline or coming back), and
  `test` for the test button. A test body holds sample values, and its `id` starts with `test_`.
- A system event has `rule.id` `system_camera_offline` or `system_camera_online`, and its `rule.name` and `message`
  are in Chinese, as in `/api/events`.
- `id` is the event's id, as in `/api/events`. `time` is the same moment as `ts`, in the PC's local time.
- `verified` follows `/api/events`. `extra` is the event's `extra`: a camera offline event carries `reason`, an
  online event `offline_s`.
- `host.name` is the configuration's `site_name`. `host.url` and `snapshot_url` are always `null` in this version.
  To get the picture, call `GET /api/events/<id>/snapshot` with a `write` key.
- Version 1 may gain fields. A field removed or renamed would make it version 2.

### 4.3 When it is sent

- An output receives the events of the zones it lists (all zones when it lists none).
- Safety alerts other than hard hats, and system events, are sent when they are recorded, with `verified: null`.
- **Hard-hat alerts** (`rule.type` `no_helmet`) are double-checked first. SayGuard waits up to 30 s for the verdict:
  - confirmed: sent with `verified: true`;
  - a false alarm: **not sent**;
  - the double-check could not decide: sent with `verified: null`;
  - no verdict within 30 s: sent with `verified: null`. If a verdict comes later and is not a false alarm, the alert is
    sent again with the same `id` and the final `verified`, under a new `X-SayGuard-Delivery`. Receivers should update
    an alert by `id`.
- Camera events do not always come in pairs: a camera deleted while offline never gets its online event.

### 4.4 Delivery and retries

- Any 2xx answer counts as delivered. Each try times out after 5 s, and redirects are not followed.
- A send is tried at most 4 times: the first try, then 3 retries after 1, 2 and 4 s. Then it is given up, and the
  output's `failed` count and `last_error` show it.
- Each output has its own queue, so a receiver that is down does not hold up the others.
- When a send is given up, the alerts queued behind it for that output are dropped as well, and are never sent later.
  The queue of one output holds at most 200 sends; beyond that the oldest is dropped.
- Nothing is kept across a restart of SayGuard: alerts not yet delivered then are lost.

**Not in this version:** a signing secret and an `X-SayGuard-Signature` header; `host.url` and `snapshot_url`; an
outbox that sends missed alerts later (after the receiver comes back or after a restart); and choosing alerts by
anything but the zone.

## 5. Examples for Windows

These examples are for Windows PowerShell 5.1, the PowerShell that comes with Windows. Use `curl.exe`, not `curl`: in
PowerShell 5.1, `curl` is another name for `Invoke-WebRequest`. Run them in order, in an empty folder, because they
write small JSON files there and later examples use what earlier ones return. JSON bodies are sent from a file
(`--data-binary "@file.json"`), because PowerShell 5.1 strips the quotes from JSON typed on the command line.

On macOS or Linux, use `curl` with the same arguments.

### 5.0 Set the address

```powershell
$SG = "http://<lan-ip>:8000"     # on the SayGuard PC itself: http://127.0.0.1:8000
[Console]::OutputEncoding = [Text.Encoding]::UTF8     # show Chinese names correctly
```

### 5.1 Check how SayGuard sees you

```powershell
curl.exe -s "$SG/api/auth/status"
```

From another computer, `local` is `false`. Then, without a key:

```powershell
curl.exe -s -w " HTTP %{http_code}`n" "$SG/api/state"
```

From the LAN this answers 401 `login_required`; on the SayGuard PC it returns the state.

### 5.2 Make a read key and a write key

This logs in with the PIN, as the dashboard does, and keeps the login cookie in `sg.cookies`. The dashboard's
**PIN & access** panel does the same with a click; then set `$KEY` and `$WKEY` to the keys it showed.

`Read-Host` asks for the PIN, so that it is not written in a command (PowerShell keeps every command line in its
history file).

```powershell
@{pin = (Read-Host "PIN")} | ConvertTo-Json | Set-Content -Path login.json -Encoding ascii
curl.exe -s -c sg.cookies -H "Content-Type: application/json" --data-binary "@login.json" "$SG/api/auth/login"
Remove-Item login.json
Set-Content -Path key.json -Encoding ascii -Value '{"name": "ERP reader", "scope": "read"}'
$out = curl.exe -s -b sg.cookies -H "Content-Type: application/json" --data-binary "@key.json" "$SG/api/auth/keys"
$out; $read = $out | ConvertFrom-Json
Set-Content -Path key.json -Encoding ascii -Value '{"name": "Rule script", "scope": "write"}'
$out = curl.exe -s -b sg.cookies -H "Content-Type: application/json" --data-binary "@key.json" "$SG/api/auth/keys"
$out; $write = $out | ConvertFrom-Json
$KEY = $read.key; $WKEY = $write.key
$H = "X-SayGuard-Key: $KEY"; $W = "X-SayGuard-Key: $WKEY"
```

The `key` field is shown only in this answer. Keep the keys somewhere safe.

### 5.3 Read with the read key

```powershell
curl.exe -s -H $H "$SG/api/state"
curl.exe -s -H $H "$SG/api/events?limit=5"
$since = [DateTimeOffset]::UtcNow.AddHours(-1).ToUnixTimeSeconds()
curl.exe -s -H $H "$SG/api/events?kind=system&since=$since"
curl.exe -s -H $H "$SG/api/cameras"
curl.exe -s -H $H "$SG/api/rules"
curl.exe -s -H $H "$SG/api/config"
```

### 5.4 Save an alert's picture

A snapshot needs the write key (or nothing, on the SayGuard PC). This needs at least one alert with a picture;
without one, the second line answers 404.

```powershell
$ev = curl.exe -s -H $H "$SG/api/events?kind=violation&limit=1" | ConvertFrom-Json
curl.exe -s -H $W -o alert.jpg -w "HTTP %{http_code}, %{size_download} bytes`n" "$SG/api/events/$($ev[0].id)/snapshot"
```

### 5.5 Rules

Ask SayGuard to draft a rule from a sentence (nothing is activated), then activate a rule, switch it off and delete
it.

The examples from here on use `zone_a`, a zone of the configurations that come with SayGuard. Use a zone key from
`/api/config` that has at least one camera: a rule whose scope has no camera answers 422
`no camera matches this scope`, and a webhook output or camera with an unknown zone key answers 422 too.

```powershell
Set-Content -Path text.json -Encoding ascii -Value '{"text": "Alert when more than 3 people are in zone A"}'
curl.exe -s -H $W -H "Content-Type: application/json" --data-binary "@text.json" "$SG/api/rules/parse"
Set-Content -Path rule.json -Encoding ascii -Value '{"rule": {"name": "Nobody in zone A at night", "type": "person_present", "zones": ["zone_a"], "time_window": {"start": "22:00", "end": "06:00"}, "min_duration_s": 3, "severity": "high", "message": "Person in zone A at night"}}'
$out = curl.exe -s -H $W -H "Content-Type: application/json" --data-binary "@rule.json" "$SG/api/rules"
$out; $rule = $out | ConvertFrom-Json
Set-Content -Path patch.json -Encoding ascii -Value '{"enabled": false}'
curl.exe -s -X PATCH -H $W -H "Content-Type: application/json" --data-binary "@patch.json" "$SG/api/rules/$($rule.id)"
curl.exe -s -X DELETE -H $W "$SG/api/rules/$($rule.id)"
```

A write without a key, or with the read key, is refused:

```powershell
curl.exe -s -w " HTTP %{http_code}`n" -H "Content-Type: application/json" --data-binary "@rule.json" "$SG/api/rules"
curl.exe -s -w " HTTP %{http_code}`n" -H $H -H "Content-Type: application/json" --data-binary "@rule.json" "$SG/api/rules"
```

The first answers 401 `login_required`, the second 403 `key_scope`, also on the SayGuard PC.

### 5.6 Webhook output

Send zone A's alerts to a receiver, test it, and look at its last result:

```powershell
Set-Content -Path hook.json -Encoding ascii -Value '{"name": "Office PC", "url": "http://<receiver-ip>:9000/sayguard", "zones": ["zone_a"]}'
$out = curl.exe -s -H $W -H "Content-Type: application/json" --data-binary "@hook.json" "$SG/api/notify/outputs"
$out; $hook = $out | ConvertFrom-Json
Set-Content -Path test.json -Encoding ascii -Value ('{"output": "' + $hook.id + '"}')
curl.exe -s -H $W -H "Content-Type: application/json" --data-binary "@test.json" "$SG/api/notify/test"
curl.exe -s -H $W "$SG/api/notify"
```

From the LAN, `/api/notify` needs the write key; the read key gets 403 `key_scope`:

```powershell
curl.exe -s -w " HTTP %{http_code}`n" -H $H "$SG/api/notify"
```

### 5.7 Add and remove a camera

`Read-Host` asks for the camera's password, for the same reason as the PIN in 5.2.

```powershell
$new = @{name = "Scaffold east"; zone = "zone_a"; brand = "hikvision"; ip = "<camera-ip>"; user = "admin"; password = (Read-Host "Camera password")}
$new | ConvertTo-Json | Set-Content -Path cam.json -Encoding ascii; Remove-Variable new
$out = curl.exe -s -H $W -H "Content-Type: application/json" --data-binary "@cam.json" "$SG/api/cameras"
$out; $cam = $out | ConvertFrom-Json
Remove-Item cam.json
```

Later, remove it:

```powershell
curl.exe -s -X DELETE -H $W "$SG/api/cameras/$($cam.id)"
```

### 5.8 Clean up

Delete the webhook output, revoke both keys and log out:

```powershell
curl.exe -s -X DELETE -H $W -w "HTTP %{http_code}`n" "$SG/api/notify/outputs/$($hook.id)"
curl.exe -s -X DELETE -b sg.cookies "$SG/api/auth/keys/$($read.id)"
curl.exe -s -X DELETE -b sg.cookies "$SG/api/auth/keys/$($write.id)"
curl.exe -s -X POST -b sg.cookies "$SG/api/auth/logout"
Remove-Item sg.cookies, key.json, text.json, rule.json, patch.json, hook.json, test.json
```

A revoked key is refused at once:

```powershell
curl.exe -s -w " HTTP %{http_code}`n" -H $H "$SG/api/state"
```

This answers 401 `bad_key`, also on the SayGuard PC.
