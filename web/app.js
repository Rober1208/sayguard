/* SayGuard dashboard: plain JavaScript with no network dependencies, because it has to run
   offline on a factory LAN.

   Why some things are done the way they are:
   - Browsers open at most ~6 HTTP/1.1 connections per host and every MJPEG <img> holds one
     open for good, so ten camera streams on one host would starve the API.  Tiles are spread
     over the two loopback names (127.0.0.1 / localhost) so two connections stay free; when no
     second name reaches the server (LAN access) a tile grabs single frames from the same
     stream instead.  ?stream=mjpeg or ?stream=poll forces one mode.
   - /api/state is polled by a self-scheduling timer (requests never overlap); events and rules
     are refetched only when their version counter changes.  The alarm (web/alarm.js) looks at
     /api/events on its own, once a second.
   - Server data is written with textContent; the report markdown is HTML-escaped before the
     small renderer adds its own tags. */
"use strict";

(() => {
  // ------------------------------------------------------------------ constants
  const MAX_PER_HOST = 6;
  const API_RESERVE = 2;
  const POLL_FPS = 6;
  const FLASH_MS = 6000;
  const HOLD_MS = 350;
  const MIN_REC_MS = 600;
  const MAX_REC_MS = 15000;
  const EVENTS_LIMIT = 30;
  const SEV = ["low", "medium", "high"];

  const OBJ_ZH = {
    "forklift": "堆高機", "hand cart": "推車", "ladder": "梯子", "fire extinguisher": "滅火器",
    "fire": "火焰", "smoke": "煙霧", "cardboard box": "箱子", "pallet": "棧板", "excavator": "挖土機",
    "crane": "吊車", "truck": "卡車", "motorcycle": "機車", "bicycle": "腳踏車", "car": "汽車",
    "safety vest": "反光背心", "cell phone": "手機", "backpack": "背包", "cigarette": "香菸",
    "knife": "刀子", "bucket": "水桶", "power drill": "電鑽", "dog": "狗",
    "robot": "機器人", "humanoid_robot": "人形機器人", "mobile_robot": "移動機器人", "transporter": "搬運車",
    "pallet_truck": "托板車",
  };

  // ------------------------------------------------------------------ i18n
  const I18N = {
    en: {
      tagline: "One UGen300 · {n} cameras · rules you can say",
      site: "Site",
      reconnecting: "Reconnecting…",
      gate_pass_title: "Entry · Pass",
      gate_gear_title: "Missing gear · No entry",
      gate_unknown_title: "Entry alert",
      gate_unknown_name: "Not registered",
      gate_unknown_sub: "Not on the list · alarm raised",
      gate_ok_gear: "Hard hat ✓ · Vest ✓",
      gate_missing: "Missing: {g}",
      gate_expires: "Pass valid until {d}",
      gate_panel_title: "Entrance check",
      gate_meta: "{cam} · {n} registered",
      gate_waiting: "Waiting for someone at the door",
      gate_waiting_sub: "Stand in front of the door camera: registered people are recognised",
      gate_log_title: "Recent entries",
      gate_log_empty: "No one yet",
      gate_log_pass: "Pass",
      gate_log_gear: "Missing gear",
      gate_log_unknown: "Not registered",
      gear_helmet: "hard hat",
      gear_vest: "reflective vest",
      speak_alert: "{cam}: {what}",
      speak_more: "{n} more alerts.",
      speak_then: "{a}. {b}",
      speak_gate_pass: "{name}, cleared. Welcome in.",
      speak_gate_gear: "{name}, please put on your {g} first.",
      speak_gate_unknown: "Unregistered person at the gate.",
      lang_group: "Language",
      kpis_label: "Key figures",
      kpi_cams: "Cameras online",
      kpi_cams_sub: "live streams",
      kpi_fps: "Frames analysed / s",
      kpi_fps_sub: "batch {b} · {ms} ms per batch",
      kpi_fps_sub0: "batched across all cameras",
      kpi_load: "Est. UGen300 load",
      kpi_load_caption: "Estimate from Hailo Model Zoo {model} (Hailo-10H, batch 8)",
      kpi_load_na: "Not measured",
      kpi_load_na_caption: "No Hailo reference for the {px} px detector; measured in Stage II",
      kpi_load_b1: "Batch 1 capacity: {n} FPS",
      kpi_rules: "Active rules",
      kpi_rules_sub: "of {n} total",
      kpi_confirmed: "Alerts confirmed · 24 h",
      kpi_confirmed_sub: "of {n} raised",
      kpi_filtered: "False alarms filtered by double-check",
      kpi_filtered_sub: "24 h · {n} awaiting check",
      kpi_filtered_na: "Hard-hat alerts only: {n} alerts from other rules are not double-checked",
      kpi_llm: "Local LLM",
      llm_online: "Online",
      llm_offline: "Offline",
      llm_fallback: "rule extractor fallback",
      kpi_site: "Workers on site",
      kpi_site_unit: "unique",
      kpi_site_sub: "{n} camera detections",
      site_workers: "Workers on site: {unique} unique ({sum} camera detections)",
      wall_title: "Live cameras",
      wall_meta: "{n} cameras · {fps} FPS target each · click to enlarge",
      wall_meta_nochip: "{n} cameras · click to enlarge",
      btn_local_copy: "Use local footage",
      btn_local_copy_tip: "Cameras that lost their stream play the same footage stored on this PC; each goes back to its live stream by itself when the stream returns",
      local_copy_on: "{n} cameras play the footage stored on this PC; each goes back to its live stream by itself.",
      local_copy_none: "Nothing switched: the cameras with local footage are still streaming.",
      local_copy_missing: "No local footage on this PC for: {names}.",
      local_copy_failed: "Could not switch to the local footage: {detail}",
      local_badge: "Local footage",
      local_badge_tip: "The stream is down: the same footage stored on this PC plays until the stream is back",
      offline: "Offline",
      connecting: "Connecting…",
      people: "People",
      no_helmet: "No hard hat",
      fps_unit: "fps",
      open_camera: "Open {name} enlarged",
      map_title: "Floor plan · each worker counted once",
      open_map: "Open the floor plan enlarged",
      map_workers: "Workers on site, each counted once",
      vehicles: "Vehicles",
      alert: "Alert",
      alerts_title: "Live alerts",
      alerts_meta: "Newest first · click a card for details",
      alerts_empty: "No alerts yet. New alerts show up here within a second.",
      vlm_confirmed: "Confirmed by double-check",
      vlm_false: "False alarm filtered",
      vlm_checking: "Checking…",
      vlm_unchecked: "Not checked",
      vlm_only_helmet: "Only hard-hat alerts are double-checked",
      seen_by: "seen by {list}",
      dist_m: "{d} m",
      dist_tip: "Distance measured on the floor plan",
      sev_high: "High",
      sev_medium: "Medium",
      sev_low: "Low",
      say_title: "Say a rule",
      say_pipeline: "Whisper → LLM → checker",
      say_pipeline_sv: "SenseVoice → LLM → checker",
      mic_idle: "Hold to talk",
      mic_idle_sub: "or click to start and stop · Mandarin or English",
      mic_rec: "Listening…",
      mic_rec_sub_hold: "Release to finish",
      mic_rec_sub_toggle: "Click again to finish",
      mic_wait: "Working…",
      mic_wait_sub: "speech to text, then text to rule",
      mic_label: "Record a spoken rule: hold to talk, or click to start and stop",
      mic_unsupported: "This browser cannot record here (needs MediaRecorder on localhost or HTTPS). Type the rule instead.",
      mic_off: "Use spoken rules on the SayGuard PC",
      mic_off_sub: "A page opened from another device gets no microphone. Type the rule here.",
      mic_denied: "Microphone access is blocked. Allow it in the browser, or type the rule.",
      mic_error: "Could not start the microphone: {detail}",
      mic_short: "Too short. Hold the button while you speak.",
      input_ph: "Type or say a safety rule…",
      input_label: "Safety rule in plain language",
      check: "Check",
      examples: "Try an example",
      transcribing: "Transcribing speech…",
      heard: "Heard in {ms} on {device}",
      heard_nochip: "Heard on {device}",
      parsing: "Turning it into a rule…",
      asr_empty: "Nothing was heard. Please try again.",
      asr_busy: "The speech model cannot load right now (memory): {detail}",
      err_asr: "Speech recognition failed: {detail}",
      err_parse: "Could not parse the rule: {detail}",
      proposal_title: "Proposed rule",
      proposal_failed: "Rule not understood",
      parser_llm: "LLM + checker",
      parser_rules: "Rule extractor",
      parser_failed: "Not understood",
      parser_llm_tip: "A small LLM proposed the rule; a deterministic checker verified the numbers, times and objects stated in the sentence",
      parser_rules_tip: "LLM offline, so the deterministic rule extractor was used",
      parser_failed_tip: "Neither the LLM nor the extractor could tell what to watch for",
      f_watch: "Watch for",
      f_where: "Where",
      f_when: "When",
      f_hold: "Hold for",
      f_severity: "Severity",
      f_message: "Alert text",
      f_repeat: "Repeat",
      any_time: "Any time",
      all_cameras: "All cameras",
      except: "except {z}",
      overnight: "overnight",
      covers: "Covers {list}",
      covers_n: "Covers {n} of {total} cameras",
      covers_none: "No camera matches this scope",
      hold_s: "{s} s before alerting",
      hold_short: "≥ {s} s",
      cooldown_s: "at most every {s} s",
      notes: "Checker notes ({n})",
      problems: "Needs fixing",
      activate: "Activate rule",
      saving: "Activating…",
      cancel: "Cancel",
      dismiss: "Dismiss",
      activated: "Rule activated: {name}",
      rules_title: "Active rules",
      rules_meta: "{on} of {n} on",
      rules_empty: "No rules yet. Say one above.",
      enable_rule: "Enable rule {name}",
      delete_rule: "Delete rule {name}",
      delete: "Delete",
      confirm_delete: "Delete the rule \"{name}\"?",
      deleted: "Rule deleted",
      rule_on: "Rule enabled",
      rule_off: "Rule paused",
      report_btn: "Daily safety report",
      report_title: "Daily safety report",
      report_loading: "Writing the report with the local LLM…",
      report_meta: "Generated by {gen} in {s}",
      report_meta_nochip: "Generated by {gen}",
      copy: "Copy",
      copied: "Copied to clipboard",
      copy_failed: "Copy failed",
      regenerate: "Regenerate",
      close: "Close",
      err_report: "Could not build the report: {detail}",
      sys_detector: "Detector",
      sys_ov: "Open vocabulary",
      sys_vlm: "Alert double-check",
      sys_asr: "Speech (ASR)",
      batch_info: "{ms} ms / batch · {cap} FPS capacity",
      ov_none: "idle (no object rules)",
      detector_error: "detection stopped",
      ov_error: "unavailable",
      ov_loading: "loading",   // object rules exist: YOLO-World + CLIP load in the background
      asr_idle: "idle · loads on first use",
      st_idle: "idle",
      st_loading: "loading",
      st_ready: "ready",
      st_disabled: "disabled",
      st_unavailable: "unavailable",
      st_error: "error",
      queue_n: "queue {n}",
      checked_n: "{n} checked",
      type_no_helmet: "Person without a hard hat",
      type_person_present: "Anyone present",
      type_person_count_over: "More than {n} people at once",
      type_object_present: "{obj} visible",
      type_object_near_person: "Person within {n} m of {art} {obj}",
      ev_time: "Time",
      ev_camera: "Camera",
      ev_zone: "Zone",
      ev_rule: "Rule",
      ev_severity: "Severity",
      ev_detail: "Detail",
      ev_spoken: "Spoken rule",
      ev_vlm: "Double-check",
      ev_track: "Track ID",
      ev_seen_by: "Seen by",
      ev_distance: "Distance",
      ev_world: "Floor position",
      snapshot_missing: "No snapshot",
      sys_event: "System event",
      sys_camera_offline: "Camera offline",
      sys_camera_online: "Camera back online",
      sys_other: "System event",
      sys_back_after: "back {d} after the outage was recorded",
      sys_not_alert: "Not a violation: not counted in the alerts",
      sys_reason_lost: "stream lost",
      sys_reason_cannot_open: "cannot connect",
      sys_reason_connecting: "no picture since connecting",
      ev_kind: "Type",
      ev_reason: "Reason",
      ev_offline_for: "From the outage being recorded to the return being recorded",
      sys_offline_note: "An outage is recorded once a camera has sent no picture for at least streams.offline_after_s (10 s by default; 60 s, or the setting if longer, while its first connection is still being made; later just after SayGuard starts, the cameras are changed or the PC wakes), and its return about 3 s after its pictures come back, if they keep coming (pictures for less than about 2 s do not count; longer for a camera slower than 2.5 fps), or once its pictures have kept coming, never streams.offline_after_s apart, for 3 times that setting (30 s by default).",
      dur_h: "{h} h {m} min",
      dur_m: "{m} min {s} s",
      dur_s: "{s} s",
      rules_here: "Rules on this camera",
      recent_here: "Recent alerts on this camera",
      map_unique: "Workers",
      map_sum: "Camera detections",
      map_zones: "Workers per zone",
      map_recent: "Recent alerts on site",
      none: "None",
      err_network: "Server unreachable",
      err_timeout: "The server took too long to answer",
      err_server: "Server error",
      err_generic: "Something went wrong: {detail}",
      btn_wizard: "Setup Wizard",
      btn_status: "Status Check",
      btn_integrations: "Integrations",
      btn_alarm_sound: "Sound Alert",
      btn_alarm_muted: "Muted",
      sound_on: "Alarm sound on",
      sound_off: "Alarm sound muted",
      alarm_unlock: "Click to enable the alarm sound",
      alarm_unsupported: "This browser cannot play the alarm sound",
      alarm_failed: "The alarm sound did not load: reload the page",
      alarm_watch_down: "The alarm cannot see new events: no answer from SayGuard",
      alarm_unlock_failed: "The browser did not allow sound yet: click again",
      alarm_unlocked: "Alarm sound enabled",
      alarm_unlocked_muted: "Alarm sound enabled, but muted: the 🔕 button turns it on",
      alarm_title: "Alarm",
      alarm_ack: "Acknowledge",
      alarm_more: "+{n} more",
      alarm_muted_note: "(muted)",
      btn_pin: "PIN Lock",
      pin_enter: "Enter the admin PIN, then press OK",
      auth_logged_in: "Logged in. This device stays logged in for 30 days.",
      auth_logged_out: "Logged out",
      auth_logout_partly: "This browser is logged out, but the SayGuard PC could not end the session. Change the PIN if this device is shared.",
      auth_wrong_pin: "Wrong PIN, try again",
      auth_locked: "Too many wrong PINs. Try again in about {min} min.",
      auth_busy: "Other PIN tries are being checked. Try again in a few seconds.",
      auth_state_unwritable: "SayGuard could not save this (its data folder cannot be written). Check the disk, then try again.",
      auth_try_again: "SayGuard is busy for a moment. Try again in a few seconds.",
      auth_bad_request: "That request was not accepted. Check what you typed and try again.",
      auth_key_refused: "That API key is not allowed to do this.",
      auth_unknown_key: "That key no longer exists.",
      auth_too_many_keys: "There are too many API keys. Revoke one first.",
      auth_no_pin: "No admin PIN is set yet. Set one in the Setup Wizard on the SayGuard PC.",
      auth_local_only: "The first PIN can only be set on the SayGuard PC itself.",
      auth_bad_pin: "The PIN must be {min} to {max} digits.",
      auth_no_login: "This configuration has no login: it only answers on the SayGuard PC.",
      auth_pin_damaged: "The PIN file cannot be read. If another program (a virus scanner, a backup) holds it, try again in a moment; if it stays like this, reset the PIN on the SayGuard PC, from an administrator prompt: python -m sayguard reset-pin --config <config file> --work <data folder>.",
      auth_login_needed: "Log in with the PIN to do this.",
      auth_failed: "That did not work: {detail}",
      access_title: "PIN & access",
      access_logged_in: "This device is logged in.",
      access_logout: "Log out",
      access_lan: "LAN access",
      access_lan_on: "On: phones and PCs on this network can open SayGuard after logging in.",
      access_lan_off: "Off: SayGuard answers on this PC only.",
      access_lan_wish_on: "Saved as on: it applies when SayGuard next starts as the service (--host auto).",
      access_lan_wish_off: "Saved as off: it applies when SayGuard next starts as the service (--host auto).",
      access_lan_enable: "Turn LAN access on",
      access_lan_disable: "Turn LAN access off",
      access_lan_restarting: "Saved. SayGuard is restarting; this page reconnects by itself.",
      access_lan_restart: "Saved. Restart the SayGuard service (or serve --host auto) for it to take effect.",
      access_lan_same: "Saved.",
      access_keys: "API keys for other systems",
      access_keys_none: "No keys yet.",
      access_key_name: "Key name, e.g. webhook test",
      access_key_scope: "What the key may do",
      access_key_scope_read: "Read only",
      access_key_scope_write: "Read and write",
      access_key_create: "Create key",
      access_key_once: "Copy this key now: it is shown only once. Send it in the X-SayGuard-Key header.",
      access_key_copy: "Copy",
      access_key_revoke: "Revoke",
      access_key_revoked: "Key revoked",
      access_change_pin: "Change the PIN",
      access_old_pin: "Current PIN",
      access_new_pin: "New PIN",
      access_new_pin2: "New PIN again",
      access_pin_mismatch: "The two new PINs differ",
      access_pin_changed: "PIN changed. Other devices have to log in again. API keys stay valid: revoke any that may be known.",
      status_load_failed: "Could not read the status",
      cctv_brand: "Brand / Model Preset",
      cctv_ip: "Camera / NVR IP",
      cctv_url: "Full stream URL (rtsp:// or http://)",
      cctv_port: "Port",
      cctv_user: "User",
      cctv_pass: "Password",
      cctv_channel: "Channel",
      cctv_test: "Test Connection",
      cctv_testing: "Testing RTSP stream…",
      cctv_substream: "Default to Sub-stream (recommended)",
      cctv_add: "Add to System",
      cctv_preview: "Camera Test Preview",
      wizard_title: "SayGuard Setup Wizard",
      wizard_step1: "1. PIN",
      wizard_step2: "2. Cameras",
      wizard_step3: "3. Safety mode",
      wizard_step4: "4. Rules",
      wizard_step5: "5. Alarm",
      diag_title: "System Health Diagnostics",
      // B6 (#33): the camera dialog (also the wizard's step 2) and the camera list
      btn_add_camera: "Add camera",
      btn_manage_cameras: "Manage",
      cam_add_title: "Add a camera",
      cam_manage_title: "Cameras",
      cam_ip_ph: "IP address, or IP:port",
      cam_url_ph: "rtsp://… or http://…",
      cam_user_ph: "User name",
      cam_pass_ph: "Password",
      cam_preview_empty: "Press “Test connection” to get one picture from the camera",
      cam_testing: "Testing…",
      cam_test_ok: "Connected · {w}×{h} · first picture after {ms}",
      cam_stream_url: "Stream: {url}",
      cam_blurred: "Faces are protected: while face blurring is on, this preview is pixelated as a whole. The live tile blurs faces only.",
      cam_incomplete: "No whole picture arrived in time, so parts of it may be grey. Test again to check.",
      cam_err_unreachable: "Cannot reach this IP address: check the IP, the port, and that the camera is on the network.",
      cam_err_bad_credentials: "Wrong user name or password.",
      cam_err_no_video: "Connected, but no picture (the camera may use a codec that is not supported).",
      cam_err_not_found: "Connected, but no picture: the camera has no such stream (check the channel and the brand).",
      cam_err_no_answer: "Connected, but no picture: nothing at this address answered as a camera stream (check the port).",
      cam_err_probe_busy: "Another camera test is running: try again in a moment.",
      cam_err_field_too_long: "A field is too long.",
      cam_err_invalid_ip: "Type only the camera's IP address (a port may follow after ':'). The user name and password have their own fields; a whole URL goes under “Custom URL”.",
      cam_err_invalid_port: "The port must be between 1 and 65535.",
      cam_err_invalid_url: "The URL must start with rtsp://, rtsps://, http:// or https:// and name the camera. Files on this PC are never opened.",
      cam_err_invalid_channel: "The channel starts at 1.",
      cam_err_single_channel: "This brand's preset addresses one camera (channel 1). For an NVR channel, use “Custom URL”.",
      cam_err_unknown_brand: "Choose a brand from the list.",
      cam_err_credentials_twice: "The URL already holds a user name or password: leave those fields empty, or take them out of the URL.",
      cam_err_invalid_stream: "The stream must be sub or main.",
      cam_err_unknown_zone: "Choose a zone from the list.",
      cam_err_settings_off: "This configuration does not save settings: cameras are set in its configuration file.",
      cam_err_site_mode: "In warehouse mode the cameras are calibrated on the floor plan and set in the configuration file.",
      cam_err_rebuilding: "Another camera change is being applied: try again in a moment.",
      cam_err_not_applied: "{detail}",
      cam_err_rebuild_failed: "{detail}",
      cam_err_secrets_unavailable: "Passwords cannot be stored on this PC.",
      cam_err_unknown_camera: "That camera no longer exists.",
      cam_err_settings_busy: "The saved settings are held open by another program: try again in a moment.",
      cam_err_starting: "SayGuard is starting: try again in a moment.",
      cam_err_invalid_camera: "{detail}",
      cam_err_base_camera_credentials: "{detail}",
      cam_err_invalid_local: "{detail}",
      cam_err_needs_password: "The stored password cannot be read on this PC: enter it again.",
      cam_err_not_network: "Only network cameras (rtsp://, http://) can be tested.",
      cam_err_invalid_credentials: "A user name or password cannot hold line breaks, tabs or other control characters.",
      cam_new_password_ph: "New password (empty: keep it)",
      cam_name: "Name",
      cam_name_ph: "e.g. Gate",
      cam_zone: "Zone",
      cam_add_btn: "Add camera",
      cam_adding: "Adding… the cameras reconnect",
      cam_added: "Camera “{name}” added",
      cam_name_needed: "Give the camera a name.",
      cam_test_first: "Test the connection first: a camera is added after a successful test.",
      cam_manage_empty: "No cameras yet.",
      cam_loading: "Loading…",
      cam_save: "Save",
      cam_saved: "Saved",
      cam_delete: "Delete",
      cam_delete_sure: "Delete?",
      cam_confirm_delete: "Press “Delete?” again to delete camera “{name}” ({id}). Its live picture stops; rules and past alerts keep its id.",
      cam_deleted: "Camera “{name}” deleted",
      cam_needs_password: "Password must be entered again",
      cam_list_failed: "Could not read the camera list: {detail}",
      cam_channel_short: "ch {n}",
      // B9 (#36): an NVR's channels, listed for the owner to tick
      cam_nvr_scan: "List NVR channels",
      cam_nvr_scanning: "Checking the user name and password once, then listing the channels… (up to about a minute and a half)",
      cam_nvr_found: "{n} of {total} channels have a picture. Tick the ones to add.",
      cam_nvr_none: "No channel of this NVR gave a picture.",
      cam_nvr_channel: "Channel {n}",
      cam_nvr_tick: "Add channel {n}",
      cam_nvr_name_label: "Name of channel {n}",
      cam_nvr_already: "Already added",
      cam_nvr_no_thumb: "Answers, but the scan ran out of time before its picture",
      cam_nvr_zone: "Zone of the ticked channels",
      cam_nvr_add_btn: "Add the ticked channels",
      cam_nvr_add_none: "Tick at least one channel.",
      cam_nvr_name_needed: "Give every ticked channel a name.",
      cam_nvr_adding: "Adding {n} cameras… the cameras reconnect",
      cam_nvr_added: "{n} cameras added",
      cam_nvr_err_bad_credentials: "Wrong user name or password. The NVR refused them; this scan tried them once and asked no channel. Check them before scanning again: every scan with a wrong password counts as one failed login on the NVR.",
      cam_nvr_err_unreachable: "Cannot reach this IP address: check the IP, the port, and that the NVR is on the network.",
      cam_nvr_err_no_answer: "Connected, but nothing at this address answered as an NVR: check the port (RTSP, 554 by default).",
      cam_nvr_err_login_unknown: "SayGuard could not tell whether the NVR accepted the user name and password, so it asked no channel (a wrong password tried on every channel could lock the account). Test the channels one at a time with “Test connection”.",
      cam_nvr_ch_not_found: "no camera",
      cam_nvr_ch_no_video: "answers, but gives no picture (codec?)",
      cam_nvr_ch_no_answer: "no answer",
      cam_nvr_ch_unreachable: "cannot be reached",
      cam_nvr_ch_bad_credentials: "refused the password",
      cam_nvr_ch_unknown: "answer not understood",
      cam_nvr_ch_not_scanned: "not checked: the scan ran out of time",
      // B15 (#43): ONVIF cameras found on this network
      cam_onvif_find: "Find ONVIF cameras",
      cam_onvif_note: "Lists the cameras on this network that answer ONVIF. Hikvision turns ONVIF off by default from firmware v5.5.0, so a camera may not appear: the brand presets work without ONVIF.",
      cam_onvif_finding: "Looking for ONVIF cameras… (about 3 seconds)",
      cam_onvif_found: "{n} ONVIF devices answered. “Use” fills in a device's address.",
      cam_onvif_more: "Only the first {n} are listed.",
      cam_onvif_none: "No ONVIF camera answered. Many cameras have ONVIF off (Hikvision from firmware v5.5.0 by default), so use a brand preset instead: choose the camera's brand and type its IP address.",
      cam_onvif_to_brand: "Choose the brand",
      cam_onvif_use: "Use",
      cam_onvif_use_label: "Use {ip}",
      cam_onvif_brand_guess: "probably {brand}",
      cam_onvif_brand_unknown: "brand unknown",
      cam_onvif_picked: "{ip} is filled in with the {brand} preset. Type the user name and password, then press “Test connection”. If the preset gives no picture, press “Get the ONVIF sub-stream” to use the stream address the camera itself gives.",
      cam_onvif_picked_unknown: "{ip}: brand unknown. Type the user name and password, then press “Get the ONVIF sub-stream”; or choose the brand and type the IP address.",
      cam_onvif_stream: "Get the ONVIF sub-stream",
      cam_onvif_streaming: "Asking the camera for its streams over ONVIF…",
      cam_onvif_stream_ok: "The camera's lowest-resolution ONVIF stream (“{profile}”, {size}) is filled in as a custom URL. Press “Test connection”.",
      cam_onvif_size_unknown: "size unknown",
      cam_onvif_err_unreachable: "Cannot reach the camera's ONVIF service: check that the camera is on the network.",
      cam_onvif_err_no_answer: "The camera's ONVIF service did not answer in time.",
      cam_onvif_err_not_onvif: "The camera did not answer as an ONVIF device: use its brand preset.",
      cam_onvif_err_needs_login: "The camera asks for a login: type its user name and password first.",
      cam_onvif_err_bad_credentials: "Wrong user name or password: the camera refused them (SayGuard tried them once).",
      cam_onvif_err_login_unknown: "SayGuard cannot answer this camera's login method: use its brand preset.",
      cam_onvif_err_no_profile: "The camera gave no usable video stream over ONVIF: use its brand preset.",
      cam_onvif_err_uri_has_credentials: "The camera's ONVIF stream address carries a user name or password, which SayGuard does not take: use its brand preset.",
      cam_err_invalid_xaddr: "This device address cannot be used: find the cameras again.",
      // B12 (#39): zone names in the camera list
      cam_zones_title: "Zone names",
      cam_zones_note: "Spoken rules use these names. Renaming keeps the zone's cameras and rules; point a camera at another zone in its row above.",
      cam_zone_zh: "Chinese name",
      cam_zone_en: "English name",
      cam_zone_saved: "Zone renamed",
      cam_err_invalid_zone_name: "This zone name cannot be used (2 to 40 characters, no line breaks, no everyday rule words, no time such as “overnight”, no words a rule reads as what to watch for such as “helmet” or “log only”): {detail}",
      cam_err_duplicate_zone_name: "A spoken rule could not tell this name from another zone's or a camera's: {detail}",
      cam_err_zone_name_is_shift: "This name overlaps a shift's name, so a spoken shift would name this zone: {detail}",
      cam_zone_gone: "This zone no longer exists: close the list and open it again.",
      cam_err_camera_name_is_shift: "This camera name is part of a shift's name, so a spoken shift would name this camera: {detail}",
      cam_err_config_unreadable: "The configuration file cannot be read right now, so nothing was saved: {detail}",
      // B12 (#39): shifts on the confirmation card
      shift_picks: "Shifts",
      shift_edit: "Edit shifts…",
      shift_title: "Shifts",
      shift_note: "Picking a shift on a rule's confirmation card copies its times into the rule. Rules already saved keep their times when a shift is changed here.",
      shift_start: "start",
      shift_end: "end",
      shift_saved: "Shifts saved",
      shift_err_settings_off: "This configuration does not save settings: shifts are set in its configuration file.",
      shift_err_invalid: "The shifts could not be saved: {detail}",
      shift_err_time: "Give {name} a start and an end time.",
      shift_err_same_time: "{name} starts and ends at the same time.",
      shift_err_config: "The saved shifts do not follow the format, so the default shifts are used: {detail}",
      // B12 (#39): a rule's sensitivity on its card
      sens: "Sensitivity",
      sens_label: "Sensitivity of “{name}”",
      sens_low: "Low",
      sens_medium: "Medium",
      sens_high: "High",
      sens_low_tip: "Fewer false alarms: waits twice as long, and counts only what the detector is fairly sure of",
      sens_low_tip_site: "Fewer false alarms: waits twice as long",
      sens_medium_tip: "As the rule was made",
      sens_high_tip: "Alerts sooner: waits half as long",
      sens_set: "Sensitivity {level}: alerts after {s} s",
      brand_hikvision: "Hikvision",
      brand_dahua: "Dahua",
      brand_uniview: "Uniview",
      brand_hanwha: "Hanwha",
      brand_vivotek: "VIVOTEK",
      brand_xmeye: "XMEye / white-label",
      brand_custom: "Custom URL",
      cam_note_hikvision: "Uses the sub-stream (channel N02).",
      cam_note_dahua: "Uses the sub-stream (subtype=1).",
      cam_note_uniview: "Uses the sub-stream (s1).",
      cam_note_hanwha: "Single cameras only (channel 1). profile2 as the sub-stream is not verified on a real camera: if the picture is wrong, use “Custom URL”.",
      cam_note_vivotek: "Single cameras only (channel 1); uses the sub-stream live2.sdp. For an NVR, use “Custom URL”.",
      cam_note_xmeye: "Common white-label cameras; uses the sub-stream (stream=1).",
      cam_note_custom: "Type the whole rtsp:// or http:// URL. A user name and password can go in their own fields.",
      wiz_cam_intro: "Add the site's cameras one by one: each is saved and starts at once. Later, “Add camera” above the live view does the same.",
      wiz_cam_added_n: "Cameras added in this wizard: {n}",
      wiz_next: "Next →",
      wiz_back: "← Back",
      // B8 (#35): the setup wizard's other steps
      wiz_pin_intro_set: "Enter the current admin PIN; fill in a new one only to change it. Rules, cameras and the other settings need a login first.",
      wiz_pin_intro_new: "Set the admin PIN. From then on, rules, cameras and the other settings need a login with it; there is no default PIN.",
      wiz_pin_current: "Current admin PIN",
      wiz_pin_current_opt: "Current admin PIN (only to change it)",
      wiz_pin_new_opt: "New PIN ({min}–{max} digits; leave empty to keep the current one)",
      wiz_pin_new_again: "New PIN again",
      wiz_pin_set: "Admin PIN ({min}–{max} digits)",
      wiz_pin_set_again: "The PIN again",
      wiz_pin_need_current: "Enter the current PIN",
      wiz_pin_mismatch: "The two PINs differ",
      wiz_pin_next: "Next: cameras →",
      wiz_pin_set_elsewhere: "A PIN was set meanwhile, in another window: enter that PIN to log in.",
      wiz_pin_set_elsewhere_in: "A PIN was set meanwhile, in another window, and this browser is logged in with it: press Next.",
      wiz_mode_intro: "Choose how this site is watched.",
      wiz_mode_helmet: "🦺 Hard-hat mode",
      wiz_mode_helmet_desc: "Each camera on its own: no hard hat, people close to machines, people where nobody may be. Works as soon as cameras are added.",
      wiz_mode_warehouse: "🗺️ Warehouse mode",
      wiz_mode_warehouse_desc: "All cameras on one floor plan: each worker counted once across cameras, distance between forklifts and people.",
      wiz_mode_helmet_here: "Hard-hat mode is plug and play: it watches as soon as cameras are added and rules are set.",
      wiz_mode_helmet_other: "The installer set this SayGuard up in warehouse mode. Hard-hat mode needs the installer to start it again with a hard-hat configuration.",
      wiz_mode_warehouse_other: "Warehouse mode needs the floor plan calibrated first (where on the plan each camera looks). Ask the installer to do it; until then SayGuard keeps working in hard-hat mode.",
      wiz_mode_saved_note: "Your choice is saved in this SayGuard's settings (local.yaml).",
      wiz_mode_warehouse_here: "Warehouse mode is running: the installer calibrated the floor plan, and the cameras come from its configuration file.",
      wiz_mode_not_saved: "This configuration does not save settings: the choice is not kept.",
      wiz_mode_name_helmet: "hard-hat mode",
      wiz_mode_name_warehouse: "warehouse mode",
      wiz_rules_intro: "Say a rule into the microphone or type it, check the card, then press “Activate rule”. You can also skip this step: the rules switched on now stay (on a first start, the default rules).",
      wiz_rules_now: "Rules switched on now: {n}",
      wiz_rules_none: "No rule is switched on yet.",
      wiz_rules_added_n: "Rules added in this wizard: {n}",
      wiz_rules_skip: "Skip: keep the rules on now",
      wiz_rules_pending: "Finish this rule first: stop the recording, wait for the check, then activate or cancel its card.",
      wiz_alarm_intro: "A high-severity alert sounds in this browser once a second until someone presses “Acknowledge”. After every page load the browser stays silent until someone clicks the page once (“Click to enable the alarm sound”).",
      wiz_alarm_switch: "Alarm sound",
      wiz_alarm_state: "Alarm sound: {state}",
      wiz_alarm_on: "On",
      wiz_alarm_off: "Off (muted)",
      wiz_alarm_where: "This switch is this browser's, the same as the 🔔 button at the top: set it on the screen the guard watches.",
      wiz_alarm_test: "Test alarm",
      wiz_alarm_test_done: "Played {n} beeps. Heard nothing? Check the speaker and its volume.",
      wiz_alarm_test_muted: "The alarm sound is off: switch it on, then test.",
      wiz_s4_pin: "✅ Admin PIN set",
      wiz_s4_cams: "Cameras: {n} added in this wizard; the dashboard now shows {total}.",
      wiz_s4_mode: "Safety mode: {mode}",
      wiz_s4_mode_pending: "Safety mode chosen: {mode}, waiting for the installer; SayGuard runs in {running} until then.",
      wiz_s4_mode_none: "Safety mode: not chosen",
      wiz_s4_rules: "Rules switched on: {n}",
      wiz_finish: "Finish",
      wiz_done: "Setup finished. The wizard no longer opens by itself; the ⚡ button at the top opens it.",
      wiz_save_failed: "The wizard's progress was not saved: {detail}",
      wiz_done_unsaved: "Wizard closed. This configuration saves no settings: the wizard's step and mode were not kept (rules are saved, and this browser keeps the sound switch).",
      wiz_unfinished: "The setup wizard is not finished: open it to go on where it was left",
    },
    zh: {
      tagline: "一台 UGen300 · {n} 支攝影機 · 用說的就能加規則",
      site: "廠區",
      reconnecting: "重新連線中…",
      gate_pass_title: "人員進場 · 通過",
      gate_gear_title: "裝備不全 · 不准進入",
      gate_unknown_title: "人員進場告警",
      gate_unknown_name: "未登記人員",
      gate_unknown_sub: "不在登記名單 · 已發出警報",
      gate_ok_gear: "安全帽 ✓ · 反光背心 ✓",
      gate_missing: "缺：{g}",
      gate_expires: "身分到期日 {d}",
      gate_panel_title: "門口人員管制",
      gate_meta: "{cam} · 已登記 {n} 人",
      gate_waiting: "等待人員到門口",
      gate_waiting_sub: "站到門口鏡頭前，登記過的人會自動認出",
      gate_log_title: "最近進出",
      gate_log_empty: "還沒有人",
      gate_log_pass: "通過",
      gate_log_gear: "裝備不全",
      gate_log_unknown: "未登記",
      gear_helmet: "安全帽",
      gear_vest: "反光背心",
      speak_alert: "{cam}，{what}",
      speak_more: "另外還有 {n} 筆警報",
      speak_then: "{a}。{b}",
      speak_gate_pass: "{name}，通過，歡迎進場",
      speak_gate_gear: "{name}，請先穿戴{g}",
      speak_gate_unknown: "門口有未登記人員",
      lang_group: "語言",
      kpis_label: "關鍵指標",
      kpi_cams: "攝影機在線",
      kpi_cams_sub: "即時串流",
      kpi_fps: "每秒分析影格",
      kpi_fps_sub: "批次 {b} · 每批 {ms} ms",
      kpi_fps_sub0: "所有攝影機批次推論",
      kpi_load: "UGen300 預估負載",
      kpi_load_caption: "依 Hailo Model Zoo {model} 數據估算（Hailo-10H，batch 8）",
      kpi_load_na: "尚未量測",
      kpi_load_na_caption: "{px} px 偵測模型沒有 Hailo 參考數據，Stage II 實測",
      kpi_load_b1: "Batch 1 容量：{n} FPS",
      kpi_rules: "啟用中規則",
      kpi_rules_sub: "共 {n} 條",
      kpi_confirmed: "已確認警報 · 24 小時",
      kpi_confirmed_sub: "共觸發 {n} 次",
      kpi_filtered: "複核濾除的誤報",
      kpi_filtered_sub: "24 小時 · {n} 筆待複核",
      kpi_filtered_na: "只複核安全帽警報：其他規則的 {n} 筆警報不經複核",
      kpi_llm: "本地 LLM",
      llm_online: "連線",
      llm_offline: "離線",
      llm_fallback: "改用規則擷取器",
      kpi_site: "現場人數",
      kpi_site_unit: "人",
      kpi_site_sub: "各鏡頭合計 {n}",
      site_workers: "現場人數：{unique} 人（各鏡頭合計 {sum}）",
      wall_title: "即時影像",
      wall_meta: "{n} 支攝影機 · 每支目標 {fps} FPS · 點擊放大",
      wall_meta_nochip: "{n} 支攝影機 · 點擊放大",
      btn_local_copy: "改用本機錄影",
      btn_local_copy_tip: "斷線的攝影機改播這台電腦裡的同一批錄影；串流恢復後會自動切回",
      local_copy_on: "{n} 支攝影機改播這台電腦裡的錄影，串流恢復後會自動切回。",
      local_copy_none: "沒有切換：有本機錄影的攝影機串流都還在。",
      local_copy_missing: "這台電腦找不到這些攝影機的本機錄影：{names}。",
      local_copy_failed: "無法改用本機錄影：{detail}",
      local_badge: "本機錄影",
      local_badge_tip: "串流中斷：先播這台電腦裡的同一批錄影，串流恢復後自動切回",
      offline: "離線",
      connecting: "連線中…",
      people: "人數",
      no_helmet: "未戴安全帽",
      fps_unit: "fps",
      open_camera: "放大檢視 {name}",
      map_title: "平面圖・每人只算一次",
      open_map: "放大檢視平面圖",
      map_workers: "現場人數（每人只算一次）",
      vehicles: "車輛",
      alert: "警報",
      alerts_title: "即時警報",
      alerts_meta: "最新在前 · 點擊卡片查看細節",
      alerts_empty: "目前沒有警報，新警報會在一秒內出現在這裡。",
      vlm_confirmed: "複核確認",
      vlm_false: "已濾除誤報",
      vlm_checking: "複核中…",
      vlm_unchecked: "未檢查",
      vlm_only_helmet: "只複核安全帽警報",
      seen_by: "鏡頭：{list}",
      dist_m: "{d} 公尺",
      dist_tip: "在平面圖上量測的距離",
      sev_high: "高",
      sev_medium: "中",
      sev_low: "低",
      say_title: "用說的加規則",
      say_pipeline: "Whisper → LLM → 檢查器",
      say_pipeline_sv: "SenseVoice → LLM → 檢查器",
      mic_idle: "按住說話",
      mic_idle_sub: "或點一下開始／結束 · 國語或英語",
      mic_rec: "聆聽中…",
      mic_rec_sub_hold: "放開即完成",
      mic_rec_sub_toggle: "再點一下完成",
      mic_wait: "處理中…",
      mic_wait_sub: "語音轉文字，再轉成規則",
      mic_label: "錄製口述規則：按住說話，或點一下開始與結束",
      mic_unsupported: "這個瀏覽器無法在此錄音（需要 localhost 或 HTTPS 與 MediaRecorder），請直接輸入規則。",
      mic_off: "語音規則請在主機上用",
      mic_off_sub: "從其他裝置開的頁面，瀏覽器不給麥克風；這裡請直接輸入規則。",
      mic_denied: "麥克風權限被封鎖，請在瀏覽器允許，或直接輸入規則。",
      mic_error: "無法啟動麥克風：{detail}",
      mic_short: "太短了，請按住按鈕再說話。",
      input_ph: "輸入或說出一條安全規則…",
      input_label: "以口語描述的安全規則",
      check: "解析",
      examples: "試試範例",
      transcribing: "語音辨識中…",
      heard: "辨識耗時 {ms}（{device}）",
      heard_nochip: "辨識完成（{device}）",
      parsing: "轉換成規則中…",
      asr_empty: "沒有聽到內容，請再試一次。",
      asr_busy: "語音模型目前無法載入（記憶體不足）：{detail}",
      err_asr: "語音辨識失敗：{detail}",
      err_parse: "規則解析失敗：{detail}",
      proposal_title: "建議規則",
      proposal_failed: "無法理解這條規則",
      parser_llm: "LLM + 檢查器",
      parser_rules: "規則擷取器",
      parser_failed: "解析失敗",
      parser_llm_tip: "小型 LLM 提出規則，再由確定性檢查器核對句中明確的數字、時間與物件",
      parser_rules_tip: "LLM 離線，改用確定性規則擷取器",
      parser_failed_tip: "LLM 與擷取器都無法判斷要偵測什麼",
      f_watch: "偵測",
      f_where: "位置",
      f_when: "時段",
      f_hold: "持續",
      f_severity: "嚴重度",
      f_message: "警報文字",
      f_repeat: "重複間隔",
      any_time: "全天",
      all_cameras: "全部攝影機",
      except: "（{z}除外）",
      overnight: "跨夜",
      covers: "涵蓋：{list}",
      covers_n: "涵蓋 {n}／{total} 支攝影機",
      covers_none: "沒有攝影機符合這個範圍",
      hold_s: "持續 {s} 秒才警報",
      hold_short: "≥ {s} 秒",
      cooldown_s: "最多每 {s} 秒一次",
      notes: "檢查器備註（{n}）",
      problems: "需要修正",
      activate: "啟用規則",
      saving: "啟用中…",
      cancel: "取消",
      dismiss: "關閉",
      activated: "已啟用規則：{name}",
      rules_title: "啟用中規則",
      rules_meta: "{on}／{n} 條啟用",
      rules_empty: "還沒有規則，在上方說一條吧。",
      enable_rule: "啟用規則「{name}」",
      delete_rule: "刪除規則「{name}」",
      delete: "刪除",
      confirm_delete: "要刪除規則「{name}」嗎？",
      deleted: "已刪除規則",
      rule_on: "規則已啟用",
      rule_off: "規則已暫停",
      report_btn: "每日安全報告",
      report_title: "每日安全報告",
      report_loading: "本地 LLM 撰寫報告中…",
      report_meta: "產生方式：{gen} · 耗時 {s}",
      report_meta_nochip: "產生方式：{gen}",
      copy: "複製",
      copied: "已複製到剪貼簿",
      copy_failed: "複製失敗",
      regenerate: "重新產生",
      close: "關閉",
      err_report: "報告產生失敗：{detail}",
      sys_detector: "偵測器",
      sys_ov: "開放詞彙",
      sys_vlm: "警報複核",
      sys_asr: "語音辨識",
      batch_info: "每批 {ms} ms · 容量 {cap} FPS",
      ov_none: "待命（沒有物件規則）",
      detector_error: "偵測已停止",
      ov_error: "無法使用",
      ov_loading: "載入中",
      asr_idle: "待命 · 第一次使用時載入",
      st_idle: "待命",
      st_loading: "載入中",
      st_ready: "就緒",
      st_disabled: "已停用",
      st_unavailable: "無法使用",
      st_error: "錯誤",
      queue_n: "佇列 {n}",
      checked_n: "已檢查 {n}",
      type_no_helmet: "有人未戴安全帽",
      type_person_present: "有人出現",
      type_person_count_over: "同時超過 {n} 人",
      type_object_present: "出現{obj}",
      type_object_near_person: "有人在{obj} {n} 公尺內",
      ev_time: "時間",
      ev_camera: "攝影機",
      ev_zone: "區域",
      ev_rule: "規則",
      ev_severity: "嚴重度",
      ev_detail: "細節",
      ev_spoken: "口述原句",
      ev_vlm: "複核",
      ev_track: "追蹤 ID",
      ev_seen_by: "鏡頭",
      ev_distance: "距離",
      ev_world: "平面位置",
      snapshot_missing: "沒有快照",
      sys_event: "系統事件",
      sys_camera_offline: "攝影機斷線",
      sys_camera_online: "攝影機恢復連線",
      sys_other: "系統事件",
      sys_back_after: "記錄斷線 {d}後恢復",
      sys_not_alert: "不是違規，不計入警報",
      sys_reason_lost: "畫面中斷",
      sys_reason_cannot_open: "無法連線",
      sys_reason_connecting: "連線後一直沒有畫面",
      ev_kind: "類型",
      ev_reason: "原因",
      ev_offline_for: "記錄斷線到記錄恢復",
      sys_offline_note: "攝影機連續至少 streams.offline_after_s 秒（預設 10 秒；第一次連線還沒結束時等 60 秒，設定更長時照設定；SayGuard 剛啟動、改過攝影機或電腦剛醒來時會更晚）沒有畫面才記一筆斷線；畫面回來、持續送約 3 秒後才記恢復（不到約 2 秒就又停的不算；比 2.5 fps 慢的攝影機更久），畫面一直有回來、空檔都短於設定秒數的，從第一張到最新一張持續設定秒數的 3 倍（預設 30 秒）也記。",
      dur_h: "{h} 小時 {m} 分",
      dur_m: "{m} 分 {s} 秒",
      dur_s: "{s} 秒",
      rules_here: "套用在此攝影機的規則",
      recent_here: "此攝影機近期警報",
      map_unique: "工人",
      map_sum: "各鏡頭合計",
      map_zones: "各區人數",
      map_recent: "現場近期警報",
      none: "無",
      err_network: "無法連線到伺服器",
      err_timeout: "伺服器回應逾時",
      err_server: "伺服器錯誤",
      err_generic: "發生錯誤：{detail}",
      btn_wizard: "設定精靈",
      btn_status: "白話狀態",
      btn_integrations: "整合",
      btn_alarm_sound: "警報音效",
      btn_alarm_muted: "已靜音",
      sound_on: "警報音效已開啟",
      sound_off: "警報音效已靜音",
      alarm_unlock: "按一下啟用警報音",
      alarm_unsupported: "這個瀏覽器無法播放警報音",
      alarm_failed: "警報音沒有載入，請重新整理頁面",
      alarm_watch_down: "警報收不到新事件：SayGuard 沒有回應",
      alarm_unlock_failed: "瀏覽器還沒有允許播放聲音，請再按一次",
      alarm_unlocked: "警報音已啟用",
      alarm_unlocked_muted: "警報音已啟用，但目前靜音：按 🔕 按鈕打開",
      alarm_title: "警報",
      alarm_ack: "知道了",
      alarm_more: "另有 {n} 筆",
      alarm_muted_note: "（已靜音）",
      btn_pin: "PIN 防護",
      pin_enter: "請輸入管理 PIN 碼，再按 OK",
      auth_logged_in: "已登入。這台裝置 30 天內不用再登入。",
      auth_logged_out: "已登出",
      auth_logout_partly: "這個瀏覽器已登出，但 SayGuard 主機沒能結束這個登入。這台裝置如果是共用的，請更改 PIN。",
      auth_wrong_pin: "PIN 碼錯誤，請重新輸入",
      auth_locked: "PIN 錯太多次，請約 {min} 分鐘後再試。",
      auth_busy: "其他 PIN 嘗試正在檢查中，請幾秒後再試。",
      auth_state_unwritable: "SayGuard 沒辦法存下來（資料夾無法寫入）。請檢查磁碟後再試。",
      auth_try_again: "SayGuard 正在忙，請幾秒後再試。",
      auth_bad_request: "這個要求沒有被接受，請檢查輸入的內容後再試。",
      auth_key_refused: "這把 API 金鑰沒有權限做這件事。",
      auth_unknown_key: "這把金鑰已經不存在。",
      auth_too_many_keys: "API 金鑰太多了，請先撤銷一把。",
      auth_no_pin: "還沒有設定管理 PIN，請在 SayGuard 主機上用「設定精靈」設定。",
      auth_local_only: "第一次設定 PIN 只能在 SayGuard 主機上操作。",
      auth_bad_pin: "PIN 碼必須是 {min}～{max} 位數字。",
      auth_no_login: "這個設定檔沒有登入功能，只能在 SayGuard 主機上使用。",
      auth_pin_damaged: "PIN 檔讀不到。如果是其他程式（防毒、備份）正在用它，請稍後再試；一直這樣的話，請在 SayGuard 主機上，用系統管理員身分執行 python -m sayguard reset-pin --config <設定檔> --work <資料資料夾> 重設 PIN。",
      auth_login_needed: "請先用 PIN 登入再操作。",
      auth_failed: "操作沒有成功：{detail}",
      access_title: "PIN 與存取",
      access_logged_in: "這台裝置已登入。",
      access_logout: "登出",
      access_lan: "區網存取",
      access_lan_on: "已開啟：同網段的手機和電腦登入後就能使用 SayGuard。",
      access_lan_off: "未開啟：只有這台電腦能使用 SayGuard。",
      access_lan_wish_on: "已存成開啟：下次以背景服務（--host auto）啟動時生效。",
      access_lan_wish_off: "已存成關閉：下次以背景服務（--host auto）啟動時生效。",
      access_lan_enable: "開啟區網存取",
      access_lan_disable: "關閉區網存取",
      access_lan_restarting: "已儲存。SayGuard 正在重新啟動，這個畫面會自己重新連線。",
      access_lan_restart: "已儲存。請重新啟動 SayGuard 背景服務（或用 serve --host auto 啟動）後生效。",
      access_lan_same: "已儲存。",
      access_keys: "給外部系統的 API 金鑰",
      access_keys_none: "還沒有金鑰。",
      access_key_name: "金鑰名稱，例如 webhook 測試",
      access_key_scope: "金鑰的權限",
      access_key_scope_read: "只能讀取",
      access_key_scope_write: "可讀可寫",
      access_key_create: "產生金鑰",
      access_key_once: "請現在複製這把金鑰，它只會顯示這一次。使用時放在 X-SayGuard-Key 標頭。",
      access_key_copy: "複製",
      access_key_revoke: "撤銷",
      access_key_revoked: "金鑰已撤銷",
      access_change_pin: "更改 PIN",
      access_old_pin: "目前的 PIN",
      access_new_pin: "新的 PIN",
      access_new_pin2: "再輸入一次新的 PIN",
      access_pin_mismatch: "兩次輸入的新 PIN 不一致",
      access_pin_changed: "PIN 已更改，其他裝置需要重新登入。API 金鑰不受影響：可能外流的請撤銷。",
      status_load_failed: "讀取狀態失敗",
      cctv_brand: "廠牌預設範本",
      cctv_ip: "設備 IP 位址",
      cctv_url: "完整串流網址（rtsp:// 或 http://）",
      cctv_port: "通訊埠",
      cctv_user: "帳號",
      cctv_pass: "密碼",
      cctv_channel: "通道編號",
      cctv_test: "測試連線",
      cctv_testing: "正在連線探測串流…",
      cctv_substream: "預設子碼流（建議：不佔用 NVR 頻寬）",
      cctv_add: "加入攝影機清單",
      cctv_preview: "連線預覽截圖",
      wizard_title: "SayGuard 首次開機設定精靈",
      wizard_step1: "1. 管理 PIN",
      wizard_step2: "2. 加攝影機",
      wizard_step3: "3. 選模式",
      wizard_step4: "4. 用說的加規則",
      wizard_step5: "5. 設定警報",
      diag_title: "系統白話狀態與故障指引",
      btn_add_camera: "新增攝影機",
      btn_manage_cameras: "管理",
      cam_add_title: "新增攝影機",
      cam_manage_title: "攝影機",
      cam_ip_ph: "IP 位址，或 IP:通訊埠",
      cam_url_ph: "rtsp://… 或 http://…",
      cam_user_ph: "帳號",
      cam_pass_ph: "密碼",
      cam_preview_empty: "按「測試連線」從攝影機抓一張畫面",
      cam_testing: "連線測試中…",
      cam_test_ok: "連線成功 · {w}×{h} · {ms} 收到第一張畫面",
      cam_stream_url: "串流：{url}",
      cam_blurred: "已保護人臉：臉部打碼開啟時，這張預覽整張以馬賽克顯示；加入後的即時畫面只遮臉部。",
      cam_incomplete: "沒有及時收到完整畫面，預覽可能有灰色區塊；可以再測一次確認。",
      cam_err_unreachable: "連不到這個 IP：請確認 IP、通訊埠，以及攝影機有接上網路。",
      cam_err_bad_credentials: "帳號或密碼錯。",
      cam_err_no_video: "連上了但沒有畫面（可能是編碼不支援）。",
      cam_err_not_found: "連上了但沒有畫面：攝影機說沒有這個串流（請確認通道和品牌）。",
      cam_err_no_answer: "連上了但沒有畫面：這個位址沒有回應攝影機串流的要求（請確認通訊埠）。",
      cam_err_probe_busy: "另一個攝影機測試正在進行，請稍後再試。",
      cam_err_field_too_long: "有欄位內容太長。",
      cam_err_invalid_ip: "IP 欄位只填攝影機的位址（可加「:通訊埠」）；帳號和密碼請填在各自的欄位，完整網址請改用「自訂網址」。",
      cam_err_invalid_port: "通訊埠必須介於 1 到 65535。",
      cam_err_invalid_url: "網址必須以 rtsp://、rtsps://、http:// 或 https:// 開頭，並包含攝影機的位址；不會開啟這台電腦上的檔案。",
      cam_err_invalid_channel: "通道從 1 開始。",
      cam_err_single_channel: "這個品牌的範本只支援單機攝影機（通道 1）；NVR 的通道請改用「自訂網址」。",
      cam_err_unknown_brand: "請從清單選擇品牌。",
      cam_err_credentials_twice: "網址裡已經有帳號或密碼：帳號和密碼欄位請留空，或把帳密從網址拿掉。",
      cam_err_invalid_stream: "碼流只能是 sub 或 main。",
      cam_err_unknown_zone: "請從清單選擇區域。",
      cam_err_settings_off: "這份設定不會存檔：攝影機要在設定檔裡改。",
      cam_err_site_mode: "倉儲模式的攝影機在平面圖上校正過，要在設定檔裡改。",
      cam_err_rebuilding: "另一個攝影機變更正在套用，請稍後再試。",
      cam_err_not_applied: "變更沒有套用。伺服器說：{detail}",
      cam_err_rebuild_failed: "變更沒有套用，攝影機也無法重新啟動。伺服器說：{detail}",
      cam_err_secrets_unavailable: "這台電腦無法儲存密碼。",
      cam_err_unknown_camera: "這支攝影機已經不在了。",
      cam_err_settings_busy: "設定檔正被其他程式開著，請稍後再試。",
      cam_err_starting: "SayGuard 正在啟動，請稍後再試。",
      cam_err_invalid_camera: "攝影機設定有誤。伺服器說：{detail}",
      cam_err_base_camera_credentials: "設定檔裡有攝影機的網址帳密無法拆開，請先在設定檔修正那支攝影機。伺服器說：{detail}",
      cam_err_invalid_local: "local.yaml 裡存的攝影機清單格式不對，請修正或移除它。伺服器說：{detail}",
      cam_err_needs_password: "這台電腦讀不出存著的密碼，請重新輸入。",
      cam_err_not_network: "只有網路攝影機（rtsp://、http://）可以測試。",
      cam_err_invalid_credentials: "帳號或密碼裡不能有換行、Tab 或其他控制字元。",
      cam_new_password_ph: "新密碼（不改請留空）",
      cam_name: "名稱",
      cam_name_ph: "例如：大門",
      cam_zone: "區域",
      cam_add_btn: "加入攝影機",
      cam_adding: "加入中…攝影機會重新連線",
      cam_added: "已加入攝影機「{name}」",
      cam_name_needed: "請幫攝影機取個名字。",
      cam_test_first: "請先測試連線：測試成功後才能加入。",
      cam_manage_empty: "還沒有攝影機。",
      cam_loading: "讀取中…",
      cam_save: "儲存",
      cam_saved: "已儲存",
      cam_delete: "刪除",
      cam_delete_sure: "確定刪除？",
      cam_confirm_delete: "再按一次「確定刪除？」就會刪除攝影機「{name}」（{id}）；即時畫面會停止，規則和過去的警報仍保留它的編號。",
      cam_deleted: "已刪除攝影機「{name}」",
      cam_needs_password: "需要重新輸入密碼",
      cam_list_failed: "讀不到攝影機清單：{detail}",
      cam_channel_short: "通道 {n}",
      // B9（#36）：列出 NVR 的通道讓老闆勾選
      cam_nvr_scan: "列出 NVR 通道",
      cam_nvr_scanning: "先核對一次帳號密碼，再列出通道…（最多約一分半）",
      cam_nvr_found: "{total} 個通道裡有 {n} 個有畫面，勾選要加入的。",
      cam_nvr_none: "這台 NVR 沒有任何通道有畫面。",
      cam_nvr_channel: "通道 {n}",
      cam_nvr_tick: "加入通道 {n}",
      cam_nvr_name_label: "通道 {n} 的名稱",
      cam_nvr_already: "已加入",
      cam_nvr_no_thumb: "有回應，但掃描時間到了，沒取到畫面",
      cam_nvr_zone: "勾選的通道放在哪個區域",
      cam_nvr_add_btn: "加入勾選的通道",
      cam_nvr_add_none: "請至少勾選一個通道。",
      cam_nvr_name_needed: "每個勾選的通道都要有名字。",
      cam_nvr_adding: "正在加入 {n} 支攝影機…攝影機會重新連線",
      cam_nvr_added: "已加入 {n} 支攝影機",
      cam_nvr_err_bad_credentials: "帳號或密碼錯：NVR 拒絕了這組帳號密碼。這次掃描只試了一次，沒有再問任何通道。請先確認帳號密碼再掃：每次用錯的密碼掃描，NVR 都會記一次登入失敗。",
      cam_nvr_err_unreachable: "連不到這個 IP：請確認 IP、通訊埠，以及 NVR 有接上網路。",
      cam_nvr_err_no_answer: "連上了，但這個位址沒有像 NVR 一樣回應：請確認通訊埠（RTSP，預設 554）。",
      cam_nvr_err_login_unknown: "SayGuard 無法確認 NVR 是否接受這組帳號密碼，所以沒有問任何通道（錯的密碼在每個通道都試一次可能鎖住帳號）。請改用「測試連線」一路一路測。",
      cam_nvr_ch_not_found: "沒有攝影機",
      cam_nvr_ch_no_video: "有回應但沒有畫面（可能是編碼不支援）",
      cam_nvr_ch_no_answer: "沒有回應",
      cam_nvr_ch_unreachable: "連不到",
      cam_nvr_ch_bad_credentials: "拒絕了密碼",
      cam_nvr_ch_unknown: "回應看不懂",
      cam_nvr_ch_not_scanned: "沒檢查到：掃描時間到了",
      cam_onvif_find: "找 ONVIF 攝影機",
      cam_onvif_note: "列出這個網路裡有開 ONVIF 的攝影機。Hikvision 從韌體 v5.5.0 起預設關閉 ONVIF，所以攝影機可能找不到；品牌範本不需要 ONVIF。",
      cam_onvif_finding: "正在找 ONVIF 攝影機…（約 3 秒）",
      cam_onvif_found: "有 {n} 台 ONVIF 裝置回應。按「使用」帶入它的位址。",
      cam_onvif_more: "只列出前 {n} 台。",
      cam_onvif_none: "沒有 ONVIF 攝影機回應。很多攝影機沒開 ONVIF（Hikvision 從韌體 v5.5.0 起預設關閉），請改用品牌範本：選攝影機的品牌，再填它的 IP。",
      cam_onvif_to_brand: "選品牌",
      cam_onvif_use: "使用",
      cam_onvif_use_label: "使用 {ip}",
      cam_onvif_brand_guess: "可能是 {brand}",
      cam_onvif_brand_unknown: "品牌不明",
      cam_onvif_picked: "已用 {brand} 範本帶入 {ip}。填好帳號密碼後按「測試連線」；範本沒有畫面時，按「用 ONVIF 取得子碼流」，改用攝影機自己給的串流網址。",
      cam_onvif_picked_unknown: "{ip}：品牌不明。填好帳號密碼後按「用 ONVIF 取得子碼流」；或選品牌再填 IP。",
      cam_onvif_stream: "用 ONVIF 取得子碼流",
      cam_onvif_streaming: "正在用 ONVIF 向攝影機要串流…",
      cam_onvif_stream_ok: "已把攝影機解析度最低的 ONVIF 串流（「{profile}」，{size}）填成自訂網址。請按「測試連線」。",
      cam_onvif_size_unknown: "解析度不明",
      cam_onvif_err_unreachable: "連不到攝影機的 ONVIF 服務：請確認攝影機有接上網路。",
      cam_onvif_err_no_answer: "攝影機的 ONVIF 服務沒有及時回應。",
      cam_onvif_err_not_onvif: "攝影機沒有像 ONVIF 裝置一樣回應：請改用品牌範本。",
      cam_onvif_err_needs_login: "攝影機要求登入：請先填帳號和密碼。",
      cam_onvif_err_bad_credentials: "帳號或密碼錯：攝影機拒絕了（SayGuard 只試了一次）。",
      cam_onvif_err_login_unknown: "SayGuard 無法回應這台攝影機的登入方式：請改用品牌範本。",
      cam_onvif_err_no_profile: "攝影機沒有用 ONVIF 給出能用的影像串流：請改用品牌範本。",
      cam_onvif_err_uri_has_credentials: "攝影機的 ONVIF 串流網址裡帶著帳號或密碼，SayGuard 不採用：請改用品牌範本。",
      cam_err_invalid_xaddr: "這個裝置位址不能用：請重新找攝影機。",
      cam_zones_title: "區域名稱",
      cam_zones_note: "口述規則時講這些名稱。改名後，區域裡的攝影機和規則都不變；要把攝影機改到別的區域，在上面那支攝影機的那一列改。",
      cam_zone_zh: "中文名稱",
      cam_zone_en: "英文名稱",
      cam_zone_saved: "已改區域名稱",
      cam_err_invalid_zone_name: "區域名稱要 2 到 40 個字、不能有換行，不能是一般規則句子裡就會出現的字，也不能帶時間（例如「夜間」）或規則會當成要看什麼的字（例如「安全帽」「記錄」）。伺服器說：{detail}",
      cam_err_duplicate_zone_name: "這個名稱和另一個區域或攝影機的名稱會搞混，口述規則時分不清。伺服器說：{detail}",
      cam_err_zone_name_is_shift: "這個名稱和班別名稱重疊，口述班別時會被當成這個區域。伺服器說：{detail}",
      cam_zone_gone: "這個區域已經不在了：請關掉清單再打開。",
      cam_err_camera_name_is_shift: "這個攝影機名稱是班別名稱的一部分，口述班別時會被當成這支攝影機。伺服器說：{detail}",
      cam_err_config_unreadable: "現在讀不到設定檔，所以沒有存檔。伺服器說：{detail}",
      shift_picks: "班別",
      shift_edit: "調整班別…",
      shift_title: "班別",
      shift_note: "在規則確認卡上選班別，會把那個班的時間存進規則；在這裡改班別時間，已經存的規則不會跟著改。",
      shift_start: "開始",
      shift_end: "結束",
      shift_saved: "已儲存班別",
      shift_err_settings_off: "這份設定不會存檔：班別要在設定檔裡改。",
      shift_err_invalid: "班別存不了。伺服器說：{detail}",
      shift_err_time: "請填{name}的開始和結束時間。",
      shift_err_same_time: "{name}的開始和結束是同一個時間。",
      shift_err_config: "存著的班別格式不對，現在用預設班別：{detail}",
      sens: "靈敏度",
      sens_label: "「{name}」的靈敏度",
      sens_low: "低",
      sens_medium: "中",
      sens_high: "高",
      sens_low_tip: "誤報少一點：等兩倍時間，而且只算偵測器比較有把握的",
      sens_low_tip_site: "誤報少一點：等兩倍時間",
      sens_medium_tip: "照規則原本的設定",
      sens_high_tip: "比較快警報：只等一半時間",
      sens_set: "靈敏度{level}：持續 {s} 秒才警報",
      brand_hikvision: "Hikvision 海康威視",
      brand_dahua: "Dahua 大華",
      brand_uniview: "Uniview 宇視",
      brand_hanwha: "Hanwha 韓華",
      brand_vivotek: "VIVOTEK 晶睿",
      brand_xmeye: "XMEye 雄邁／白牌",
      brand_custom: "自訂網址",
      cam_note_hikvision: "使用子碼流（通道 N02）。",
      cam_note_dahua: "使用子碼流（subtype=1）。",
      cam_note_uniview: "使用子碼流（s1）。",
      cam_note_hanwha: "只支援單機攝影機（通道 1）；子碼流用 profile2 未經實機驗證，畫面不對時請改用「自訂網址」。",
      cam_note_vivotek: "只支援單機攝影機（通道 1），使用子碼流 live2.sdp；NVR 請改用「自訂網址」。",
      cam_note_xmeye: "工廠常見的白牌攝影機，使用子碼流（stream=1）。",
      cam_note_custom: "輸入完整的 rtsp:// 或 http:// 網址；帳號密碼可以填在各自的欄位。",
      wiz_cam_intro: "一支一支加入現場的攝影機：每一支加入後會馬上存檔並開始分析。之後也可以用「即時影像」上方的「新增攝影機」。",
      wiz_cam_added_n: "這次精靈加入的攝影機：{n} 支",
      wiz_next: "下一步 →",
      wiz_back: "← 上一步",
      wiz_pin_intro_set: "請輸入目前的管理 PIN 碼；要更改時再填新的 PIN 碼。設定規則、攝影機和其他設定都需要先登入。",
      wiz_pin_intro_new: "請設定管理 PIN 碼。設好之後，設定規則、攝影機和其他設定都需要先用它登入；沒有預設 PIN。",
      wiz_pin_current: "目前的管理 PIN 碼",
      wiz_pin_current_opt: "目前的管理 PIN 碼（只有要更改 PIN 時才需要）",
      wiz_pin_new_opt: "新的 PIN 碼（{min}~{max} 位數字；不更改請留空）",
      wiz_pin_new_again: "再輸入一次新的 PIN 碼",
      wiz_pin_set: "設定管理 PIN 碼（{min}~{max} 位數字）",
      wiz_pin_set_again: "再輸入一次 PIN 碼",
      wiz_pin_need_current: "請輸入目前的 PIN 碼",
      wiz_pin_mismatch: "兩次輸入的 PIN 碼不一致",
      wiz_pin_next: "下一步：接攝影機 →",
      wiz_pin_set_elsewhere: "另一個視窗剛剛已經設好 PIN：請輸入那組 PIN 登入。",
      wiz_pin_set_elsewhere_in: "另一個視窗剛剛已經設好 PIN，這個瀏覽器也已經用它登入：直接按下一步。",
      wiz_mode_intro: "請選擇這個場地的防護模式：",
      wiz_mode_helmet: "🦺 安全帽模式",
      wiz_mode_helmet_desc: "每支攝影機各自偵測：未戴安全帽、靠近機具、不該有人的地方有人。加好攝影機就能用。",
      wiz_mode_warehouse: "🗺️ 倉儲模式",
      wiz_mode_warehouse_desc: "所有攝影機對到同一張平面圖：跨攝影機人員不重複計數、堆高機與人員的距離。",
      wiz_mode_helmet_here: "安全帽模式插上就能用：攝影機加好、規則訂好就開始偵測。",
      wiz_mode_helmet_other: "這台 SayGuard 是安裝人員設定的倉儲模式；要改成安全帽模式，需要安裝人員改用安全帽模式的設定檔重新啟動。",
      wiz_mode_warehouse_other: "倉儲模式要先做平面圖校正（每支攝影機看到的是平面圖上的哪裡），請安裝人員處理；校正好之前，SayGuard 照安全帽模式運作。",
      wiz_mode_saved_note: "這裡的選擇會存進這台 SayGuard 的設定（local.yaml）。",
      wiz_mode_warehouse_here: "目前是倉儲模式：平面圖已由安裝人員校正，攝影機由設定檔決定。",
      wiz_mode_not_saved: "這份設定不會存檔，這裡的選擇不會保留。",
      wiz_mode_name_helmet: "安全帽模式",
      wiz_mode_name_warehouse: "倉儲模式",
      wiz_rules_intro: "對著麥克風講一條規則，或用打字的，確認卡片內容後按「啟用規則」。也可以略過這一步：目前啟用的規則照舊（第一次開機時就是預設規則）。",
      wiz_rules_now: "目前啟用的規則：{n} 條",
      wiz_rules_none: "目前沒有啟用的規則。",
      wiz_rules_added_n: "這次精靈加入的規則：{n} 條",
      wiz_rules_skip: "略過，保留目前的規則",
      wiz_rules_pending: "請先完成這條規則：停止錄音、等解析完成，再按「啟用規則」或「取消」。",
      wiz_alarm_intro: "出現高嚴重度事件時，這個瀏覽器會每秒響一次，直到有人按「知道了」。每次重新載入頁面後，要先在頁面上點一下（「按一下啟用警報音」），瀏覽器才會出聲。",
      wiz_alarm_switch: "警報音",
      wiz_alarm_state: "警報音：{state}",
      wiz_alarm_on: "開",
      wiz_alarm_off: "關（靜音）",
      wiz_alarm_where: "這個開關只對這個瀏覽器有效，和上方的 🔔 按鈕是同一個：請在警衛看的那台螢幕上設定。",
      wiz_alarm_test: "測試警報",
      wiz_alarm_test_done: "已播放 {n} 聲。沒聽到的話，請檢查喇叭和音量。",
      wiz_alarm_test_muted: "警報音目前關閉：打開開關再測試。",
      wiz_s4_pin: "✅ 管理 PIN 已設定",
      wiz_s4_cams: "攝影機：這次精靈加入 {n} 支，畫面上現在共有 {total} 支。",
      wiz_s4_mode: "防護模式：{mode}",
      wiz_s4_mode_pending: "選的防護模式：{mode}，要等安裝人員處理；在那之前 SayGuard 照{running}運作。",
      wiz_s4_mode_none: "防護模式：還沒選",
      wiz_s4_rules: "啟用中的規則：{n} 條",
      wiz_finish: "完成設定",
      wiz_done: "設定完成。精靈之後不會再自己跳出來；需要時按上方的 ⚡ 設定精靈。",
      wiz_save_failed: "精靈進度沒有存到：{detail}",
      wiz_done_unsaved: "精靈已關閉。這份設定不會存檔：精靈的步驟和模式沒有保留（規則照樣存起來，警報音開關由這個瀏覽器記住）。",
      wiz_unfinished: "設定精靈還沒完成：打開它，從上次停下的地方接著做",
    },
  };

  const store = {
    get(key) { try { return window.localStorage.getItem(key); } catch { return null; } },
    set(key, value) { try { window.localStorage.setItem(key, value); } catch { /* storage blocked */ } },
  };

  let lang = (new URLSearchParams(location.search).get("lang") || store.get("sayguard.lang")) === "zh" ? "zh" : "en";

  function t(key, vars) {
    let s = (I18N[lang] && I18N[lang][key]) ?? I18N.en[key] ?? key;
    if (vars) for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(String(v));
    return s;
  }

  // ------------------------------------------------------------------ helpers
  const $ = (id) => document.getElementById(id);
  const SVGNS = "http://www.w3.org/2000/svg";
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const isNum = (v) => typeof v === "number" && Number.isFinite(v);
  const numOr = (v, fallback = null) => (isNum(v) ? v : fallback);
  const locale = () => (lang === "zh" ? "zh-TW" : "en-GB");
  const sep = () => (lang === "zh" ? "、" : ", ");
  const ucfirst = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);

  function h(tag, props, ...kids) {
    const node = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v == null || v === false) continue;
        if (k === "class") node.className = v;
        else if (k === "text") node.textContent = v;
        else if (k === "dataset") Object.assign(node.dataset, v);
        else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v === true ? "" : String(v));
      }
    }
    for (const kid of kids.flat()) {
      if (kid == null || kid === false) continue;
      node.append(kid instanceof Node ? kid : String(kid));
    }
    return node;
  }

  const ICONS = {
    person: "M12 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM5 20.5c0-3.9 3.1-6.5 7-6.5s7 2.6 7 6.5",
    nohat: "M4.5 15.5a7.5 7.5 0 0 1 15 0M2.5 15.5h19M10.5 8.2V6.5h3v1.7M3.5 3.5l17 17",
    check: "M5 12.5l4.5 4.5L19 7.5",
    x: "M6 6l12 12M18 6L6 18",
    minus: "M6 12h12",
    trash: "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
    copy: "M9 9h11v11H9zM15 9V4H4v11h5",
    refresh: "M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7",
    camoff: "M3 3l18 18M10.5 6H15l2 3h2a1 1 0 0 1 1 1v7.5M17 19H5a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1h2",
    shield: "M12 3l8 3v6c0 4.5-3.4 8-8 9-4.6-1-8-4.5-8-9V6zM9 12l2 2 4-4",
    dist: "M3 12h18M6.5 8.5L3 12l3.5 3.5M17.5 8.5L21 12l-3.5 3.5",
    truck: "M2.5 6.5h11v9h-11zM13.5 9.5h4l3 3.5v2.5h-7M5 18a1.5 1.5 0 1 0 3 0a1.5 1.5 0 1 0-3 0M15 18a1.5 1.5 0 1 0 3 0a1.5 1.5 0 1 0-3 0",
  };

  function icon(name, cls = "ico") {
    const svg = document.createElementNS(SVGNS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", cls);
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(SVGNS, "path");
    path.setAttribute("d", ICONS[name] || "");
    svg.append(path);
    return svg;
  }

  function setText(id, text) {
    const node = $(id);
    if (node && node.textContent !== text) node.textContent = text;
  }

  const fmt1 = (v) => (isNum(v) ? v.toFixed(1) : "–");
  const fmtInt = (v) => (isNum(v) ? Math.round(v).toLocaleString(locale()) : "–");
  const fmtMs = (v) => (!isNum(v) ? "–" : v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`);
  // B16: no chip numbers (frame rates, times, the load) where a model runs on the UGen300: they are never shown to
  // others (AGENTS.md section 8, item 9).  Hidden too until /api/config has answered, so none flashes up first.
  const chipHidden = () => !S.config || S.config.hide_chip_numbers !== false;
  const fmtNumber = (v) => (!isNum(v) ? "?" : Number.isInteger(v) ? String(v) : String(+v.toFixed(1)));
  // a rule's hold in seconds: a sensitivity switch halves it (B12), so 0.25 s must not show as 0.3
  const fmtSec = (v) => (!isNum(v) ? "?" : String(+v.toFixed(2)));

  function fmtTime(ts) {
    if (!isNum(ts)) return "–";
    return new Date(ts * 1000).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  }

  function fmtDateTime(ts) {
    if (!isNum(ts)) return "–";
    return new Date(ts * 1000).toLocaleString(locale(), {
      month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    });
  }

  const sevKey = (s) => (SEV.includes(s) ? s : "medium");
  const sevChip = (s) => h("span", { class: `sev sev-${sevKey(s)}`, text: t(`sev_${sevKey(s)}`) });

  // ------------------------------------------------------------------ state
  const S = {
    config: null,
    site: null,
    cams: [],
    camMap: new Map(),
    state: null,
    rules: [],
    rulesLoaded: false,
    events: [],
    rulesVersion: null,
    eventsVersion: null,
    eventsLoaded: false,
    seen: new Set(),
    fails: 0,
    offline: false,
    skewMs: 0,
    proposal: null,
    shifts: null,         // GET /api/shifts (B12): {shifts, saved, error, saves_settings}, or null when unreadable
    heardNote: "",
    busy: false,
    newRuleId: null,
    camModal: null,
    camManage: null,      // the camera list dialog while it is open: { changed() }
    configRetryAt: 0,     // after a redraw threw: when to fetch /api/config again (Date.now())
    wiz: null,            // the setup wizard while it is open or a 401's PIN prompt stands in front of it (B8)
    gate: null,           // GET /api/gate while the door check is on (sayguard/gate.py), else null
    gateBuiltFor: null,   // the door camera buildWall put in the door panel (null: none)
    gateNow: null,        // the door panel's card: the latest door decision (an event)
    gateLog: [],          // the door panel's list: the last decisions, newest first
    gateTimer: 0,
  };

  const serverNow = () => Date.now() + S.skewMs;
  const zoneName = (z) => {
    const names = S.config && S.config.zones && S.config.zones[z];
    if (names) return names[lang] || names.en || z;
    const planZone = S.site && Array.isArray(S.site.zones) ? S.site.zones.find((x) => x && x.id === z) : null;
    return planZone ? planZone.name || z : z || "";
  };
  const camName = (id) => (S.camMap.get(id) || {}).name || id;
  const objName = (o) => (lang === "zh" ? OBJ_ZH[o] || o : o) || "?";

  // ------------------------------------------------------------------ site mode
  const MAP_ID = "map";   // reserved tile id: the server routes /stream/map ahead of /stream/{cam_id}
  const camTag = (id) => String(id || "").toUpperCase();
  const camLabel = (id) => (camName(id) !== id ? `${camTag(id)} · ${camName(id)}` : camTag(id));
  const fmtDist = (m) => t("dist_m", { d: m < 10 ? m.toFixed(1) : String(Math.round(m)) });
  const siteStatus = () => (S.site && S.state && S.state.site && typeof S.state.site === "object" ? S.state.site : null);

  // One alert per worker, however many cameras see them.  Outside site mode these fields are
  // ignored, so the single-camera dashboard renders exactly as it always has.
  function siteInfo(ev) {
    const x = ev && ev.extra;
    if (!S.site || !x || typeof x !== "object" || !isNum(x.global_id)) return null;
    return {
      cams: Array.isArray(x.cameras) ? x.cameras.filter((c) => typeof c === "string" && c) : [],
      dist: numOr(x.distance_m),
      world: Array.isArray(x.world) && isNum(x.world[0]) && isNum(x.world[1]) ? x.world : null,
    };
  }


  // ------------------------------------------------------------------ API
  // status, detail (the text errDetail shows) and code: the "code" of an object detail
  // ({"code", "message"}, docs/INTERFACES.md section 4), otherwise null
  class ApiError extends Error {
    constructor(status, detail, code = null, retryAfter = null) {
      super(detail);
      this.status = status;
      this.detail = detail;
      this.code = code;
      this.retryAfter = retryAfter;      // seconds, from a 429's or 503's Retry-After header
    }
  }

  function errCode(data) {
    const d = data && data.detail;
    return d && typeof d === "object" && !Array.isArray(d) && typeof d.code === "string" ? d.code : null;
  }

  function errDetail(data, status) {
    const d = data && data.detail;
    if (typeof d === "string" && d) return d;
    if (d && typeof d === "object" && !Array.isArray(d) && typeof d.message === "string" && d.message) return d.message;
    if (Array.isArray(d)) return d.map((x) => (x && x.msg) || JSON.stringify(x)).join("; ");
    if (status >= 500) return `${t("err_server")} (${status})`;
    return `HTTP ${status}`;
  }

  // 401 (B5): the request needed a login, so the PIN prompt opens (noLogin: the login requests themselves)
  async function api(path, { method = "GET", json, form, timeout = 15000, noLogin = false } = {}) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), timeout);
    const init = { method, signal: ctl.signal, cache: "no-store", credentials: "same-origin", headers: {} };
    if (json !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(json);
    } else if (form) {
      init.body = form;
    }
    let res;
    let text = "";
    try {
      res = await fetch(path, init);
      text = await res.text();
    } catch (e) {
      throw new ApiError(0, e && e.name === "AbortError" ? t("err_timeout") : t("err_network"));
    } finally {
      clearTimeout(timer);
    }
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = null; }
    if (!res.ok) {
      const err = new ApiError(res.status, errDetail(data, res.status), errCode(data),
                               Number(res.headers.get("Retry-After")) || null);
      if (res.status === 401 && !noLogin) requireLogin();
      throw err;
    }
    return data;
  }
  // docs/INTERFACES.md section 12: other packages' scripts share the dashboard's api, its language and its
  // /api/state poll (B13).  A listener that throws is logged and does not stop the others or the poll.
  const langFns = [];
  const stateFns = [];
  function tell(fns, arg) {
    for (const fn of fns) {
      try { fn(arg); } catch (e) { console.error(e); }
    }
  }
  window.SayGuard = Object.assign(window.SayGuard || {}, {
    api,
    lang: () => lang,
    onLang(fn) { if (typeof fn === "function") langFns.push(fn); },
    onState(fn) { if (typeof fn === "function") stateFns.push(fn); },
  });

  // Coalesces bursts: a call while a fetch is running schedules exactly one more run.
  function makeLoader(fn) {
    let running = false;
    let again = false;
    return async function run() {
      if (running) { again = true; return; }
      running = true;
      try {
        do { again = false; await fn(); } while (again);
      } finally {
        running = false;
      }
    };
  }

  // ------------------------------------------------------------------ polling
  let pollTimer = 0;
  let pollInFlight = false;

  function schedulePoll(ms) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(pollState, ms);
  }

  async function pollState() {
    if (pollInFlight) return;
    pollInFlight = true;
    let delay = 1000;
    try {
      const st = await api("/api/state", { timeout: 5000 });
      if (!st || typeof st !== "object") throw new ApiError(0, "bad state");
      // a restarted server counts rule and event versions from zero again: refetch both
      if (st.boot && S.boot && st.boot !== S.boot) { S.rulesLoaded = false; S.eventsLoaded = false; }
      if (st.boot) S.boot = st.boot;
      // the cameras, their names or zones, or the whole site configuration changed (here or on another
      // dashboard): fetch /api/config again and redraw in place.  Never a page reload: a reloaded page is
      // silent until someone clicks it (browser autoplay rules), so the alarm would miss the next alert.
      if (st.config_id && S.configId && st.config_id !== S.configId && Date.now() >= S.configRetryAt) refreshConfig();
      if (st.config_id && !S.configId) S.configId = st.config_id;
      S.state = st;
      S.fails = 0;
      if (isNum(st.time)) S.skewMs = st.time * 1000 - Date.now();
      setOffline(false);
      renderState();
      tell(stateFns, st);
      if (!S.rulesLoaded || st.rules_version !== S.rulesVersion) loadRules();
      if (!S.eventsLoaded || st.events_version !== S.eventsVersion) loadEvents();
    } catch (e) {
      if (e && e.status === 401) {     // from the LAN before logging in: the PIN prompt is open, not offline
        delay = 3000;
      } else {
        S.fails += 1;
        if (S.fails >= 2) setOffline(true);
        delay = Math.min(5000, 1000 * S.fails);
      }
    } finally {
      pollInFlight = false;
      schedulePoll(document.hidden ? Math.max(delay, 3000) : delay);
    }
  }

  // detector class names inside an alert detail, in the UI language
  const OBJ_KEYS = Object.keys(OBJ_ZH).sort((a, b) => b.length - a.length);   // "humanoid_robot" before "robot"
  function detailText(d) {
    let s = String(d);
    if (lang === "zh") for (const k of OBJ_KEYS) s = s.split(k).join(OBJ_ZH[k]);
    return s.replace(/_/g, " ");
  }

  function setOffline(off) {
    if (off === S.offline) return;
    S.offline = off;
    $("conn").hidden = !off;
    document.body.classList.toggle("is-stale", off);
    if (!off) restartStreams();
  }

  const loadRules = makeLoader(async () => {
    const version = S.state ? S.state.rules_version : null;
    try {
      const list = await api("/api/rules");
      S.rules = Array.isArray(list) ? list.filter((r) => r && r.id) : [];
      S.rulesLoaded = true;
      S.rulesVersion = version;
      renderRules();
      renderKpis();
      if (S.camModal) S.camModal.update();
    } catch { /* retried on the next poll: the version still differs */ }
  });

  const loadEvents = makeLoader(async () => {
    const version = S.state ? S.state.events_version : null;
    try {
      const list = await api(`/api/events?limit=${EVENTS_LIMIT}`);
      const events = Array.isArray(list) ? list.filter((e) => e && e.id) : [];
      const fresh = [];
      if (!S.eventsLoaded) gateSeed(events);      // the door panel: the decisions from before the page opened
      for (const ev of events) {
        if (S.seen.has(ev.id)) continue;
        S.seen.add(ev.id);
        if (S.eventsLoaded) fresh.push(ev);
      }
      if (S.seen.size > 1000) S.seen = new Set(events.map((e) => e.id));
      S.events = events;
      S.eventsVersion = version;
      S.eventsLoaded = true;
      renderAlerts(new Set(fresh.map((e) => e.id)));
      renderAlarmUi();          // the alarm bar names a system event in this page's language once it is listed
      const now = serverNow();
      for (const ev of fresh.slice().reverse()) {
        if (ev.rule_id === "system_camera_online") continue;   // a camera coming back is no alarm: no red flash
        const recent = isNum(ev.ts) && now - ev.ts * 1000 < 60000;
        if (isGateEvent(ev)) {
          gateAdd(ev);                                         // the door panel's card and list
          if (recent) speakGatePass(ev);                       // missing gear / not registered: read as alarms
          if (ev.rule_id === "gate_pass") continue;            // someone let in: a green card, no red flash
        }
        if (recent) for (const id of alertTiles(ev)) flashTile(id, ev);
      }
      if (S.camModal) S.camModal.update();
    } catch { /* retried on the next poll */ }
  });

  // ------------------------------------------------------------------ KPIs
  function renderState() {
    renderKpis();
    renderWallState();
    renderSys();
    updateVerdicts();
    if (S.camModal) S.camModal.update();
  }

  function renderKpis() {
    const st = S.state || {};
    const cams = st.cameras && typeof st.cameras === "object" ? st.cameras : null;
    const total = S.cams.length || (cams ? Object.keys(cams).length : 0);
    const online = cams ? Object.values(cams).filter((c) => c && c.online).length : null;
    setText("kCams", online == null ? "–" : String(online));
    setText("kCamsTotal", total ? `/${total}` : "");

    const noChip = chipHidden();
    $("kpis").classList.toggle("no-chip", noChip);
    $("kFpsBox").hidden = noChip;
    $("kLoadBox").hidden = noChip;
    if (!noChip) renderChipKpis(st);
    else for (const id of ["kFps", "kFpsSub", "kLoad", "kLoadPct", "kLoadCaption"]) setText(id, "");

    const enabled = S.rules.filter((r) => r.enabled !== false).length;
    setText("kRules", S.rulesLoaded ? String(enabled) : "–");
    setText("kRulesSub", S.rulesLoaded ? t("kpi_rules_sub", { n: S.rules.length }) : "");

    const a = st.alerts_24h || {};
    setText("kConfirmed", fmtInt(a.confirmed));
    setText("kConfirmedSub", isNum(a.total) ? t("kpi_confirmed_sub", { n: fmtInt(a.total) }) : "");
    setText("kFiltered", fmtInt(a.false_alarms));
    // unchecked = hard-hat alerts still waiting for the double-check; other rule types are never checked (not_applicable)
    setText("kFilteredSub", isNum(a.unchecked) ? t("kpi_filtered_sub", { n: fmtInt(a.unchecked) }) : "");
    const filteredSub = $("kFilteredSub");
    if (filteredSub) filteredSub.title = isNum(a.not_applicable) && a.not_applicable > 0 ? t("kpi_filtered_na", { n: fmtInt(a.not_applicable) }) : "";

    const llmModel = (S.config && S.config.models && S.config.models.llm) || "";
    const on = st.llm_online;
    const dot = $("kLlmDot");
    dot.classList.toggle("is-on", on === true);
    dot.classList.toggle("is-off", on === false);
    setText("kLlm", on === true ? t("llm_online") : on === false ? t("llm_offline") : "–");
    setText("kLlmSub", on === false ? `${llmModel} · ${t("llm_fallback")}` : llmModel);

    if (S.site) {
      // the gap between the two numbers is the point: one worker in three views counts once
      const site = siteStatus() || {};
      const unique = numOr(site.unique_people);
      const sum = numOr(site.camera_sum);
      setText("kSite", unique == null ? "–" : String(unique));
      setText("kSiteUnit", unique == null ? "" : t("kpi_site_unit"));
      setText("kSiteSub", sum == null ? "" : t("kpi_site_sub", { n: fmtInt(sum) }));
      $("kSiteBox").title = unique == null ? "" : t("site_workers", { unique, sum: sum == null ? "–" : fmtInt(sum) });
    }
  }

  // "Frames analysed / s" and "Est. UGen300 load": shown only where no model runs on the UGen300 (chipHidden)
  function renderChipKpis(st) {
    const stats = st.stats || {};
    setText("kFps", fmt1(stats.frames_per_s));
    setText("kFpsSub", isNum(stats.batch_size) && stats.batch_size > 0
      ? t("kpi_fps_sub", { b: fmt1(stats.batch_size), ms: fmt1(stats.det_batch_ms) })
      : t("kpi_fps_sub0"));

    const hl = st.hailo || {};
    const ref = (S.config && S.config.hailo_reference) || {};
    const cap8 = numOr(hl.capacity_batch8, numOr(ref.fps_batch8));
    const cap1 = numOr(hl.capacity_batch1, numOr(ref.fps_batch1));
    const demand = numOr(hl.demand_fps);
    // warehouse mode runs a 960 px detector: Hailo's 640 px figures do not apply, so no estimate
    const comparable = hl.comparable !== false;
    let pct = comparable ? numOr(hl.load_batch8_pct) : null;
    if (comparable && pct == null && demand != null && cap8) pct = (100 * demand) / cap8;
    setText("kLoad", !comparable ? t("kpi_load_na")
      : demand != null && cap8 ? `${Math.round(demand)} / ${Math.round(cap8)} FPS` : "–");
    setText("kLoadPct", pct != null ? `${Math.round(pct)}%` : "");
    const meter = $("kLoadMeter");
    const fill = Math.max(0, Math.min(100, pct || 0));
    $("kLoadFill").style.width = `${fill}%`;
    meter.classList.toggle("is-warn", pct != null && pct >= 70 && pct < 90);
    meter.classList.toggle("is-crit", pct != null && pct >= 90);
    meter.setAttribute("aria-valuenow", String(Math.round(fill)));
    const tick = $("kLoadTick");
    if (comparable && cap1 && cap8 && cap1 < cap8) {
      tick.style.display = "block";
      tick.style.left = `${(100 * cap1) / cap8}%`;
      tick.title = t("kpi_load_b1", { n: Math.round(cap1) });
    } else {
      tick.style.display = "none";
    }
    const model = String(hl.model || ref.model || "yolov8s").replace(/^yolo/i, "YOLO");
    setText("kLoadCaption", comparable ? t("kpi_load_caption", { model }) : t("kpi_load_na_caption", { px: hl.imgsz || "?" }));
  }

  // ------------------------------------------------------------------ camera wall
  const tiles = new Map();

  // The floor plan is a tile like any camera (/stream/map), so it shares the stream budget,
  // the poll fallback and the reconnect logic.
  function makeTile(id, name, badges, open, cls = "tile") {
    const img = h("img", { class: "tile-img", alt: "", decoding: "async", draggable: "false" });
    const waitText = h("span", { class: "wait-text" });
    const offText = h("span", { class: "off-text" });
    const alertTag = h("span", { class: "tile-alert" });
    const nameEl = h("span", { class: "tile-name", text: name });
    const zone = h("span", { class: "tile-zone" });
    const tile = h("figure", { class: cls, tabindex: "0", role: "button", dataset: { cam: id } },
      h("div", { class: "tile-media" },
        img,
        h("div", { class: "tile-wait" }, h("span", { class: "spin", "aria-hidden": "true" }), waitText),
        h("div", { class: "tile-off" }, icon("camoff"), offText),
        alertTag),
      h("figcaption", { class: "tile-cap" },
        nameEl,
        zone,
        h("span", { class: "tile-badges" }, badges)));
    const T = {
      id, tile, img, waitText, offText, alertTag, nameEl, zone,
      mode: "mjpeg", origin: "", errors: 0, everLoaded: false, retry: 0, flashTimer: 0,
      poll: { due: 0, fails: 0, busy: false }, objUrl: null,
    };
    tile.addEventListener("click", open);
    tile.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); }
    });
    img.addEventListener("load", () => markFrame(T));
    img.addEventListener("error", () => onStreamError(T));
    tiles.set(id, T);
    return T;
  }

  // Tiles leaving the page: their stream connection is closed now (a removed <img> can keep loading its
  // MJPEG stream, and the browser has only ~6 connections per host), and nothing restarts it later.
  function dropTiles() {
    for (const T of tiles.values()) {
      T.gone = true;
      clearTimeout(T.retry);
      clearTimeout(T.flashTimer);
      T.img.removeAttribute("src");
      if (T.objUrl) URL.revokeObjectURL(T.objUrl);
      T.objUrl = null;
    }
    tiles.clear();
  }

  // After a config change: the same cameras in the same order (a rename, another zone) keep their tiles
  // and streams; anything else builds the wall again.
  function syncWall() {
    const want = [...(S.site ? [MAP_ID] : []), ...S.cams.map((c) => c.id)];
    if (want.join("\n") !== [...tiles.keys()].join("\n") || gateCamId() !== S.gateBuiltFor) {
      buildWall();
      return;
    }
    for (const T of tiles.values()) {
      if (T.isMap) continue;
      T.cam = S.camMap.get(T.id);
      T.nameEl.textContent = T.cam.name || T.id;
    }
    renderWallLabels();
  }

  function buildWall() {
    const wall = $("wall");
    dropTiles();
    wall.textContent = "";
    const door = gateCamId();                  // the door camera goes in the door panel, not on the wall
    const doorView = $("gateView");
    if (doorView) doorView.textContent = "";
    S.gateBuiltFor = door && doorView ? door : null;
    if (S.site) {
      const people = h("span", { class: "v" }, "–");
      const vehicles = h("span", { class: "v" }, "–");
      const peopleBadge = h("span", { class: "badge badge-people" }, icon("person"), people);
      const vehBadge = h("span", { class: "badge badge-veh" }, icon("truck"), vehicles);
      const T = makeTile(MAP_ID, t("map_title"), [peopleBadge, vehBadge], openMap, "tile tile-map");
      Object.assign(T, { isMap: true, people, vehicles, peopleBadge, vehBadge });
      wall.append(T.tile);
    }
    for (const cam of S.cams) {
      const people = h("span", { class: "v" }, "–");
      const nohat = h("span", { class: "v" }, "–");
      const fps = h("span", { class: "v" }, "–");
      const peopleBadge = h("span", { class: "badge badge-people" }, icon("person"), people);
      const nohatBadge = h("span", { class: "badge badge-nohat" }, icon("nohat"), nohat);
      const fpsBadge = h("span", { class: "badge badge-fps" }, fps);
      const localBadge = h("span", { class: "badge badge-local", hidden: "" });     // B16: playing the local copy
      const atDoor = cam.id === S.gateBuiltFor;
      const T = makeTile(cam.id, cam.name || cam.id, [peopleBadge, nohatBadge, fpsBadge], () => openCamera(cam.id),
        atDoor ? "tile tile-door" : "tile");
      T.tile.querySelector(".tile-media").append(localBadge);      // on the picture: the caption has no room left
      Object.assign(T, { cam, people, nohat, fps, peopleBadge, nohatBadge, fpsBadge, localBadge });
      (atDoor ? doorView : wall).append(T.tile);
    }
    renderWallLabels();
    renderGatePanel();
    setupStreams();
  }

  function renderWallLabels() {
    const fpsTarget = S.config ? S.config.fps_target : null;
    // B16: no frame rate next to the chip, not even the target
    setText("wallMeta", !S.cams.length ? "" : chipHidden() ? t("wall_meta_nochip", { n: S.cams.length })
      : t("wall_meta", { n: S.cams.length, fps: isNum(fpsTarget) ? fmtNumber(fpsTarget) : "–" }));
    for (const T of tiles.values()) {
      if (T.isMap) {
        T.nameEl.textContent = t("map_title");
        T.zone.textContent = S.site.name || "";
        T.tile.setAttribute("aria-label", t("open_map"));
        T.waitText.textContent = t("connecting");
        T.offText.textContent = t("offline");
        T.peopleBadge.title = t("map_workers");
        T.vehBadge.title = t("vehicles");
        continue;
      }
      T.zone.textContent = zoneName(T.cam.zone);
      T.tile.setAttribute("aria-label", t("open_camera", { name: T.cam.name || T.id }));
      T.waitText.textContent = t("connecting");
      T.offText.textContent = t("offline");
      T.peopleBadge.title = t("people");
      T.nohatBadge.title = t("no_helmet");
      T.localBadge.textContent = t("local_badge");
      T.localBadge.title = t("local_badge_tip");
    }
    const lb = $("btnLocalCopy");
    if (lb) lb.title = t("btn_local_copy_tip");
  }

  function renderWallState() {
    const cams = (S.state && S.state.cameras) || {};
    // B16: the one click for a pulled cable, once a camera with a local copy is recorded offline (offline_since: not
    // while it is still connecting after a start)
    const lb = $("btnLocalCopy");
    if (lb) lb.hidden = !S.cams.some((cam) => cam.has_local_copy && cams[cam.id]
      && cams[cam.id].online === false && !!cams[cam.id].offline_since && !cams[cam.id].local_copy);
    for (const T of tiles.values()) {
      if (T.isMap) {
        const site = siteStatus() || {};
        if (T.img.naturalWidth > 0) markFrame(T);
        T.people.textContent = isNum(site.unique_people) ? String(site.unique_people) : "–";
        T.vehicles.textContent = isNum(site.vehicles) ? String(site.vehicles) : "–";
        continue;
      }
      const c = cams[T.id];
      const local = !!c && c.local_copy === true;      // offline, but the local copy's pictures are coming
      T.tile.classList.toggle("is-offline", !!c && c.online === false && !local);
      T.localBadge.hidden = !local;
      if (T.img.naturalWidth > 0) markFrame(T);
      const people = c ? numOr(c.people) : null;
      const nohat = c ? numOr(c.no_helmet) : null;
      const fps = c ? numOr(c.fps) : null;
      T.people.textContent = people == null ? "–" : String(people);
      T.nohat.textContent = nohat == null ? "–" : String(nohat);
      T.nohatBadge.classList.toggle("is-hot", (nohat || 0) > 0);
      T.fpsBadge.hidden = chipHidden();      // B16: the analysed frame rate is the chip's
      T.fps.textContent = fps == null || chipHidden() ? "–" : `${fps.toFixed(1)} ${t("fps_unit")}`;
    }
  }

  function markFrame(T) {
    if (!T.everLoaded || T.errors) {
      T.everLoaded = true;
      T.errors = 0;
    }
    T.tile.classList.add("has-frame");
  }

  // A site alert lights the floor plan and every camera that sees the worker, not only the one
  // that took the snapshot.
  function alertTiles(ev) {
    const site = siteInfo(ev);
    return site ? [MAP_ID, ...new Set([ev.cam_id, ...site.cams])] : [ev.cam_id];
  }

  function flashTile(camId, ev) {
    const T = tiles.get(camId);
    if (!T) return;
    T.alertTag.textContent = isSystem(ev) ? sysTitle(ev) : ev.message || ev.rule_name || t("alert");
    T.tile.classList.remove("flash");
    void T.tile.offsetWidth; // restart the pulse when a second alert lands during the first
    T.tile.classList.add("flash");
    clearTimeout(T.flashTimer);
    T.flashTimer = setTimeout(() => T.tile.classList.remove("flash"), FLASH_MS);
  }

  // ------------------------------------------------------------------ streams
  const streamMode = new URLSearchParams(location.search).get("stream");
  let grabActive = 0;
  let pumpTimer = 0;

  function aliasOrigin() {
    const host = location.hostname;
    const alt = host === "127.0.0.1" ? "localhost" : host === "localhost" ? "127.0.0.1" : null;
    return alt ? `${location.protocol}//${alt}${location.port ? `:${location.port}` : ""}` : null;
  }

  const mjpegOnPage = () => [...tiles.values()].filter((T) => T.mode === "mjpeg" && !T.origin).length;

  function setupStreams() {
    const alias = streamMode ? null : aliasOrigin();
    // #53/#138 (16 cameras): when some tiles have to grab single frames, the grabs share the page's host with the
    // API, and pumpPolls lets at least one run; one fewer stream on the page then keeps API_RESERVE connections free
    // for /api/state and the alarm's /api/events (with 4 there, Chrome on laptop 2 starved them: "Alerts get no new
    // events")
    const grabs = alias && tiles.size > 2 * MAX_PER_HOST - API_RESERVE;
    const pageCap = MAX_PER_HOST - API_RESERVE - (grabs ? 1 : 0);
    let onAlias = 0;
    let onPage = 0;
    for (const T of tiles.values()) {
      if (streamMode === "poll") {
        T.mode = "poll";
      } else if (streamMode === "mjpeg") {
        T.mode = "mjpeg";
        T.origin = "";
      } else if (alias && onAlias < MAX_PER_HOST) {
        T.mode = "mjpeg";
        T.origin = alias;
        onAlias += 1;
      } else if (alias && onPage < pageCap) {
        T.mode = "mjpeg";
        T.origin = "";
        onPage += 1;
      } else {
        T.mode = "poll";
      }
      if (T.mode === "mjpeg") startMjpeg(T, false);
    }
    if ([...tiles.values()].some((T) => T.mode === "poll")) ensurePump();
  }

  function startMjpeg(T, bust) {
    clearTimeout(T.retry);
    if (T.gone) return;
    const url = `${T.origin}/stream/${encodeURIComponent(T.id)}${bust ? `?r=${Date.now()}` : ""}`;
    T.img.src = url;
  }

  function onStreamError(T) {
    if (T.mode !== "mjpeg" || T.gone) return;
    T.tile.classList.remove("has-frame");
    T.errors += 1;
    // the second loopback name never delivered a frame while the API answers: it does not reach the server
    if (T.origin && !T.everLoaded && T.errors >= 2 && !S.offline && S.state) {
      T.mode = "poll";
      T.origin = "";
      T.img.removeAttribute("src");
      ensurePump();
      return;
    }
    clearTimeout(T.retry);
    T.retry = setTimeout(() => startMjpeg(T, true), Math.min(15000, 1000 * 2 ** Math.min(T.errors, 4)));
  }

  function restartStreams() {
    for (const T of tiles.values()) {
      if (T.mode === "mjpeg") startMjpeg(T, true);
      else T.poll.due = 0;
    }
  }

  function ensurePump() {
    if (!pumpTimer) pumpTimer = setTimeout(pumpPolls, 0);
  }

  function pumpPolls() {
    pumpTimer = 0;
    const allowed = Math.max(1, Math.min(3, MAX_PER_HOST - API_RESERVE - mjpegOnPage()));
    const now = performance.now();
    const cams = (S.state && S.state.cameras) || {};
    const due = [];
    for (const T of tiles.values()) {
      if (T.mode !== "poll" || T.poll.busy || T.poll.due > now) continue;
      if (cams[T.id] && cams[T.id].online === false) { T.poll.due = now + 5000; continue; }
      due.push(T);
    }
    due.sort((a, b) => a.poll.due - b.poll.due);
    while (grabActive < allowed && due.length) grab(due.shift());
    pumpTimer = setTimeout(pumpPolls, 40);
  }

  async function grab(T) {
    const P = T.poll;
    P.busy = true;
    grabActive += 1;
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 4000);
    try {
      const jpeg = await readOneFrame(`/stream/${encodeURIComponent(T.id)}`, ctl.signal);
      if (T.gone) return;               // the tile left the page while its frame was on the way
      showFrame(T, jpeg);
      P.fails = 0;
      // hidden or occluded windows (e.g. one being screen-recorded) keep updating, just slower
      P.due = performance.now() + (document.hidden ? 1000 : 1000 / POLL_FPS);
    } catch {
      P.fails += 1;
      P.due = performance.now() + Math.min(10000, 400 * 2 ** Math.min(P.fails, 5));
    } finally {
      clearTimeout(timer);
      ctl.abort();
      P.busy = false;
      grabActive -= 1;
    }
  }

  async function readOneFrame(url, signal) {
    const res = await fetch(url, { signal, cache: "no-store" });
    if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
    const reader = res.body.getReader();
    let buf = new Uint8Array(0);
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) throw new Error("stream closed");
        if (value && value.length) buf = concatBytes(buf, value);
        const frame = jpegFromPart(buf);
        if (frame) return frame;
        if (buf.length > 8e6) throw new Error("no frame boundary");
      }
    } finally {
      reader.cancel().catch(() => {});
    }
  }

  function concatBytes(a, b) {
    const out = new Uint8Array(a.length + b.length);
    out.set(a, 0);
    out.set(b, a.length);
    return out;
  }

  function indexOfBytes(buf, seq, from = 0) {
    outer: for (let i = from; i <= buf.length - seq.length; i++) {
      for (let j = 0; j < seq.length; j++) if (buf[i + j] !== seq[j]) continue outer;
      return i;
    }
    return -1;
  }

  const HEADER_END = [13, 10, 13, 10];
  const JPEG_END = [0xff, 0xd9];
  const latin1 = new TextDecoder("latin1");

  // One multipart part: "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: N\r\n\r\n<jpeg>\r\n"
  function jpegFromPart(buf) {
    const end = indexOfBytes(buf, HEADER_END);
    if (end < 0) return null;
    const start = end + 4;
    const m = /content-length:\s*(\d+)/i.exec(latin1.decode(buf.subarray(0, end)));
    if (m) {
      const len = Number(m[1]);
      return buf.length >= start + len ? buf.slice(start, start + len) : null;
    }
    const eoi = indexOfBytes(buf, JPEG_END, start);
    return eoi >= 0 ? buf.slice(start, eoi + 2) : null;
  }

  function showFrame(T, bytes) {
    const url = URL.createObjectURL(new Blob([bytes], { type: "image/jpeg" }));
    const old = T.objUrl;
    T.objUrl = url;
    T.img.src = url;
    const release = () => { if (old) URL.revokeObjectURL(old); };
    if (T.img.decode) T.img.decode().then(release, release);
    else setTimeout(release, 1000);
  }

  // ------------------------------------------------------------------ alerts feed
  const cards = new Map();

  function verdict(ev) {
    if (ev.verified === true) return { cls: "vlm-ok", icon: "check", text: t("vlm_confirmed") };
    if (ev.verified === false) return { cls: "vlm-false", icon: "x", text: t("vlm_false") };
    const vs = S.state && S.state.verifier ? S.state.verifier.state : null;
    const pending = !ev.verify_note && ev.rule_type === "no_helmet" && vs && vs !== "disabled" && vs !== "unavailable"
      && isNum(ev.ts) && serverNow() - ev.ts * 1000 < 300000;
    if (pending) return { cls: "vlm-checking", spin: true, text: t("vlm_checking") };
    return { cls: "vlm-none", icon: "minus", text: t("vlm_unchecked") };
  }

  function verdictNote(ev) {
    if (ev.verify_note) return String(ev.verify_note);
    return ev.rule_type && ev.rule_type !== "no_helmet" ? t("vlm_only_helmet") : "";
  }

  function verdictBadge(ev) {
    const v = verdict(ev);
    const note = verdictNote(ev);
    return h("span", { class: `vlm ${v.cls}`, title: note || null },
      v.spin ? h("span", { class: "spin", "aria-hidden": "true" }) : icon(v.icon),
      h("span", { text: v.text }));
  }

  const alertSig = (ev) => [ev.verified, ev.verify_note || "", lang, verdict(ev).cls].join("|");
  const snapUrl = (id) => `/api/events/${encodeURIComponent(id)}/snapshot`;

  // ------------------------------------------------------------------ door check panel (sayguard/gate.py)
  // While the door check is on, the door camera leaves the wall for a panel of its own above it (the captain, 12/6:
  // "not among the live cameras, a bigger area of its own"): the door camera big, who is at the door, the last
  // entries.  The door tile is still one of the wall's tiles (buildWall puts it in the panel), so it shares their
  // stream budget, poll fallback and reconnects.  A decision stays on the card for GATE_HOLD_MS, then the card
  // waits for the next person; the list keeps the last GATE_LOG_N.  A registered person shows the photo taken
  // when they were registered; someone not registered shows the event's snapshot (face pixelated).
  const GATE_HOLD_MS = 20000;
  const GATE_LOG_N = 5;
  const GEAR = ["helmet", "vest"];
  const gateKind = (g) => (["pass", "gear", "unknown"].includes(g && g.kind) ? g.kind : "unknown");
  const isGateEvent = (ev) => !!(ev && ev.rule_type === "gate" && ev.extra && ev.extra.gate);

  // the camera the panel shows: the door check is on and its camera is one of the configuration's
  const gateCamId = () => (S.gate && S.gate.enabled && S.camMap.has(S.gate.camera) ? S.gate.camera : null);

  async function loadGate() {
    try {
      const g = await api("/api/gate", { timeout: 6000 });
      S.gate = g && typeof g === "object" && g.enabled ? g : null;
    } catch {
      S.gate = null;                 // no door check (or no answer yet): the door camera stays on the wall
    }
  }

  function renderGatePanel() {
    const panel = $("gatePanel");
    if (!panel) return;
    const door = gateCamId();
    panel.hidden = !door;
    if (!door) return;
    const n = Array.isArray(S.gate.people) ? S.gate.people.length : 0;
    setText("gateMeta", t("gate_meta", { cam: camName(door), n }));
    renderGateNow();
    renderGateLog();
  }

  function renderGateNow() {
    const box = $("gateNow");
    if (!box) return;
    clearTimeout(S.gateTimer);
    const ev = S.gateNow;
    const age = ev && isNum(ev.ts) ? serverNow() - ev.ts * 1000 : Infinity;
    if (!isGateEvent(ev) || age > GATE_HOLD_MS) {
      box.className = "gate-now gate-wait";
      box.replaceChildren(
        h("div", { class: "gate-wait-icon", "aria-hidden": "true" }, icon("person")),
        h("div", { class: "gate-body" },
          h("div", { class: "gate-title", text: t("gate_waiting") }),
          h("div", { class: "gate-sub", text: t("gate_waiting_sub") })));
      return;
    }
    S.gateTimer = setTimeout(renderGateNow, Math.max(250, GATE_HOLD_MS - age + 50));
    const g = ev.extra.gate;
    const kind = gateKind(g);
    const p = g.person || null;
    const img = h("img", { class: "gate-photo", alt: "" });
    img.addEventListener("error", () => img.remove());
    img.src = p && p.photo ? `/api/gate/photo/${encodeURIComponent(p.id)}` : snapUrl(ev.id);
    const body = h("div", { class: "gate-body" },
      h("div", { class: "gate-title", text: t(`gate_${kind}_title`) }),
      h("div", { class: "gate-name", text: p ? (p.id ? `${p.name} / ${p.id}` : p.name) : t("gate_unknown_name") }));
    if (kind === "unknown") {
      body.append(h("div", { class: "gate-sub", text: t("gate_unknown_sub") }));
    } else {
      // who: the gallery's note and the pass's last valid day (scripts/gate_enroll.py --note / --expires)
      if (p && p.note) body.append(h("div", { class: "gate-sub gate-note", text: p.note }));
      if (p && p.expires) body.append(h("div", { class: "gate-sub", text: t("gate_expires", { d: String(p.expires).replace(/-/g, "/") }) }));
      if (p && p.company) body.append(h("div", { class: "gate-sub", text: p.company }));
      const missing = new Set(g.missing || []);
      body.append(h("div", { class: "gate-checks" }, GEAR.map((k) => h("span",
        { class: `gate-chk ${missing.has(k) ? "is-no" : "is-ok"}`, text: `${t(`gear_${k}`)} ${missing.has(k) ? "✗" : "✓"}` }))));
    }
    body.append(h("div", { class: "gate-when num", text: fmtTime(ev.ts) }));
    box.className = `gate-now gate-${kind}`;
    box.replaceChildren(img, body);
  }

  function renderGateLog() {
    const list = $("gateLog");
    if (!list) return;
    if (!S.gateLog.length) {
      list.replaceChildren(h("li", { class: "gate-log-empty", text: t("gate_log_empty") }));
      return;
    }
    list.replaceChildren(...S.gateLog.map((ev) => {
      const g = ev.extra.gate;
      const kind = gateKind(g);
      return h("li", { class: `gate-log-item gate-${kind}` },
        h("span", { class: "gate-log-time num", text: fmtTime(ev.ts) }),
        h("span", { class: "gate-log-who", text: g.person ? g.person.name : t("gate_unknown_name") }),
        h("span", { class: "gate-log-res", text: t(`gate_log_${kind}`) }));
    }));
  }

  // the first events the page loads: the latest decision (still on the card if it is recent) and the list
  function gateSeed(events) {
    const gates = events.filter(isGateEvent).sort((a, b) => b.ts - a.ts);
    S.gateLog = gates.slice(0, GATE_LOG_N);
    S.gateNow = gates[0] || null;
    renderGateNow();
    renderGateLog();
  }

  // a new decision: on the card and at the top of the list
  function gateAdd(ev) {
    if (!S.gateLog.some((e) => e.id === ev.id)) {
      S.gateLog = [ev, ...S.gateLog].sort((a, b) => b.ts - a.ts).slice(0, GATE_LOG_N);
    }
    if (!S.gateNow || !(ev.ts < S.gateNow.ts)) S.gateNow = ev;
    renderGateNow();
    renderGateLog();
  }

  // System events (kind "system", rule_id system_...: a camera going offline and coming back) are not
  // violations: no snapshot, no double-check, their own look, and text in the dashboard's language
  // (docs/INTERFACES.md section 10).
  const isSystem = (ev) => ev.kind === "system" || String(ev.rule_id || "").startsWith("system_");
  const SYS_ICON = { system_camera_offline: "camoff", system_camera_online: "check" };

  function fmtDur(secs) {
    const n = Math.max(0, Math.round(Number(secs) || 0));
    const hh = Math.floor(n / 3600);
    const mm = Math.floor((n % 3600) / 60);
    const ss = n % 60;
    return hh ? t("dur_h", { h: hh, m: mm }) : mm ? t("dur_m", { m: mm, s: ss }) : t("dur_s", { s: ss });
  }

  function sysTitle(ev) {
    const known = ev.rule_id === "system_camera_offline" || ev.rule_id === "system_camera_online";
    return known ? t(`sys_${String(ev.rule_id).slice(7)}`) : ev.message || ev.rule_name || t("sys_other");
  }

  function sysDetail(ev) {
    const extra = ev.extra && typeof ev.extra === "object" ? ev.extra : {};
    if (ev.rule_id === "system_camera_offline" && extra.reason) {
      const key = `sys_reason_${extra.reason}`;
      return I18N.en[key] ? t(key) : String(extra.reason);
    }
    if (ev.rule_id === "system_camera_online" && isNum(extra.offline_s)) return t("sys_back_after", { d: fmtDur(extra.offline_s) });
    return "";
  }

  const evTitle = (ev) => (isSystem(ev) ? sysTitle(ev) : ev.message || ev.rule_name || "—");
  const evStatus = (ev) => (isSystem(ev) ? t("sys_event") : verdict(ev).text);

  function sysBadge(ev, withDetail = true) {
    const detail = withDetail ? sysDetail(ev) : "";
    return h("span", { class: "sys-badge", title: t("sys_not_alert") },
      icon("shield"), h("span", { text: detail ? `${t("sys_event")} · ${detail}` : t("sys_event") }));
  }

  function thumb(ev) {
    const box = h("div", { class: "alert-thumb" });
    if (isSystem(ev)) {
      box.classList.add("is-system");
      box.append(icon(SYS_ICON[ev.rule_id] || "shield", "ico sys-ico"));
      return box;
    }
    if (!ev.snapshot) {
      box.append(h("span", { class: "thumb-missing", text: t("snapshot_missing") }));
      return box;
    }
    const img = h("img", { src: snapUrl(ev.id), alt: "", loading: "lazy", decoding: "async" });
    img.addEventListener("error", () => {
      img.remove();
      box.append(h("span", { class: "thumb-missing", text: t("snapshot_missing") }));
    }, { once: true });
    box.append(img);
    return box;
  }

  function alertCard(ev) {
    const node = h("article", { class: "alert", tabindex: "0", role: "button" });
    node.append(thumb(ev), h("div", { class: "alert-body" }));
    node.addEventListener("click", () => openEvent(ev.id));
    node.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openEvent(ev.id); }
    });
    node.addEventListener("animationend", (e) => { if (e.animationName === "glow") node.classList.remove("is-new"); });
    return node;
  }

  function fillAlertCard(node, ev) {
    const sev = sevKey(ev.severity);
    const sys = isSystem(ev);
    const title = evTitle(ev);
    const where = [ev.cam_name || camName(ev.cam_id), zoneName(ev.zone)].filter(Boolean).join(" · ");
    node.className = `alert sev-${sev}${sys ? " is-system" : ""}${ev.verified === false ? " is-false" : ""}${node.classList.contains("is-new") ? " is-new" : ""}`;
    node.title = sys ? t("sys_not_alert") : [ev.rule_name, ev.extra && ev.extra.detail].filter(Boolean).join(" — ");
    node.setAttribute("aria-label", `${sys ? t("sys_event") : t(`sev_${sev}`)}: ${title}, ${where}, ${fmtTime(ev.ts)}, ${sys ? sysDetail(ev) || t("sys_not_alert") : verdict(ev).text}`);
    if (sys) {
      node.querySelector(".alert-body").replaceChildren(
        h("div", { class: "alert-top" }, sevChip(sev), h("span", { class: "alert-time", text: fmtTime(ev.ts) })),
        h("div", { class: "alert-title", text: title }),
        h("div", { class: "alert-meta", text: where }),
        h("div", { class: "alert-foot" }, sysBadge(ev)));
      return;
    }
    const site = siteInfo(ev);
    const trail = site && site.cams.length
      ? h("div", { class: "alert-trail", text: t("seen_by", { list: site.cams.map(camTag).join(" · ") }), title: site.cams.map(camLabel).join(", ") })
      : null;
    const dist = site && site.dist != null
      ? h("span", { class: "alert-dist", title: t("dist_tip") }, icon("dist"), fmtDist(site.dist))
      : null;
    const body = node.querySelector(".alert-body");
    body.replaceChildren(...[
      h("div", { class: "alert-top" }, sevChip(sev), h("span", { class: "alert-time", text: fmtTime(ev.ts) })),
      h("div", { class: "alert-title", text: title }),
      h("div", { class: "alert-meta", text: where }),
      trail,
      h("div", { class: dist ? "alert-foot has-dist" : "alert-foot" }, verdictBadge(ev), dist),
    ].filter(Boolean));
  }

  function renderAlerts(freshIds = new Set()) {
    const list = $("alerts");
    if (!S.eventsLoaded) return;
    if (!S.events.length) {
      cards.clear();
      list.replaceChildren(h("div", { class: "alerts-empty" }, icon("shield"), h("span", { text: t("alerts_empty") })));
      return;
    }
    const empty = list.querySelector(".alerts-empty");
    if (empty) empty.remove();
    const keep = new Set();
    const nodes = S.events.map((ev) => {
      keep.add(ev.id);
      let c = cards.get(ev.id);
      if (!c) {
        c = { node: alertCard(ev), sig: "" };
        cards.set(ev.id, c);
      }
      if (freshIds.has(ev.id)) c.node.classList.add("is-new");
      const sig = alertSig(ev);
      if (sig !== c.sig) {
        fillAlertCard(c.node, ev);
        c.sig = sig;
      }
      return c.node;
    });
    for (const id of [...cards.keys()]) if (!keep.has(id)) cards.delete(id);
    nodes.forEach((node, i) => {
      if (list.children[i] !== node) list.insertBefore(node, list.children[i] || null);
    });
    while (list.children.length > nodes.length) list.lastElementChild.remove();
  }

  // "Checking…" depends on the verifier state and on the alert's age, so re-check every poll.
  function updateVerdicts() {
    for (const ev of S.events) {
      const c = cards.get(ev.id);
      if (!c) continue;
      const sig = alertSig(ev);
      if (sig !== c.sig) {
        fillAlertCard(c.node, ev);
        c.sig = sig;
      }
    }
  }

  // ------------------------------------------------------------------ rule wording
  function whatText(r) {
    const n = fmtNumber(r.threshold);
    const obj = objName(r.object);
    let s;
    switch (r.type) {
      case "no_helmet": s = t("type_no_helmet"); break;
      case "person_present": s = t("type_person_present"); break;
      case "person_count_over": s = t("type_person_count_over", { n }); break;
      case "object_present": s = t("type_object_present", { obj }); break;
      case "object_near_person": s = t("type_object_near_person", { n, obj, art: /^[aeiou]/i.test(String(obj || "")) ? "an" : "a" }); break;
      default: s = String(r.type || "?");
    }
    return lang === "en" ? ucfirst(s) : s;
  }

  // Mirrors Rule.covers / covers_any on the server.  In site mode a camera sees several floor-plan
  // zones (cam.zones), so "in aisle 3" covers every camera that sees aisle 3.
  function ruleAppliesTo(r, cam) {
    const cams = Array.isArray(r.cameras) && r.cameras.length ? r.cameras : ["*"];
    if (!cams.includes("*") && !cams.includes(cam.id)) return false;
    const seen = Array.isArray(cam.zones) && cam.zones.length ? cam.zones : [cam.zone];
    if (Array.isArray(r.zones) && r.zones.length && !seen.some((z) => r.zones.includes(z))) return false;
    if (Array.isArray(r.zones_exclude) && seen.every((z) => r.zones_exclude.includes(z))) return false;
    return true;
  }

  function whereText(r) {
    const cams = Array.isArray(r.cameras) && r.cameras.length ? r.cameras : ["*"];
    const zones = Array.isArray(r.zones) ? r.zones : [];
    const excl = Array.isArray(r.zones_exclude) ? r.zones_exclude : [];
    const all = cams.includes("*");
    let s;
    if (all && !zones.length) s = t("all_cameras");
    else if (all) s = zones.map(zoneName).join(sep());
    else {
      s = cams.filter((c) => c !== "*").map(camName).join(sep());
      if (zones.length) s += ` (${zones.map(zoneName).join(sep())})`;
    }
    if (excl.length) s += (lang === "zh" ? "" : " ") + t("except", { z: excl.map(zoneName).join(sep()) });
    return s;
  }

  function coverText(r) {
    const matched = S.cams.filter((c) => ruleAppliesTo(r, c));
    if (!S.cams.length) return { text: "", bad: false };
    if (!matched.length) return { text: t("covers_none"), bad: true };
    if (matched.length <= 4) return { text: t("covers", { list: matched.map((c) => c.name || c.id).join(sep()) }), bad: false };
    return { text: t("covers_n", { n: matched.length, total: S.cams.length }), bad: false };
  }

  // ------------------------------------------------------------------ shifts (B12, #39)
  // GET /api/shifts: the site's shifts, for the confirmation card's quick picks and to name a rule's time window.
  // Quietly skipped when it cannot be read (the LAN before the login: noLogin, so no PIN prompt opens for it); the
  // card then offers no picks.  Fetched at start, before each parse and after the shifts are edited.
  const loadShifts = makeLoader(async () => {
    try {
      const res = await api("/api/shifts", { timeout: 6000, noLogin: true });
      S.shifts = res && Array.isArray(res.shifts) ? res : null;
    } catch { /* no quick picks */ }
    renderProposal();
    renderRules();
  });
  const shiftList = () => (S.shifts && Array.isArray(S.shifts.shifts) ? S.shifts.shifts.filter((s) => s && s.id && s.start && s.end) : []);
  const shiftName = (s) => { const n = (s && s.name) || {}; return n[lang] || n.en || n.zh || s.id; };
  const shiftOf = (tw) => (tw && tw.start ? shiftList().find((s) => s.start === tw.start && s.end === tw.end) || null : null);

  function whenText(r) {
    const tw = r.time_window;
    if (!tw || !tw.start || !tw.end) return t("any_time");
    const overnight = tw.end < tw.start;
    const shift = shiftOf(tw);
    return `${shift ? `${shiftName(shift)} ` : ""}${tw.start}–${tw.end}${overnight ? ` (${t("overnight")})` : ""}`;
  }

  // The confirmation card's quick picks: each shift, and "any time".  A pick copies the shift's times into the draft;
  // the rule keeps them if the shift is changed later (sayguard/shifts.py).
  function shiftPicks(r) {
    const list = shiftList();
    if (!list.length) return null;
    const cur = r.time_window && r.time_window.start ? r.time_window : null;
    // while the sentence's time is a problem (「夜班結束後」) no pick is shown as chosen, "any time" included: the owner
    // has to choose one
    const P = S.proposal;
    const open = !!P && !P.timePicked && Array.isArray((P.res || {}).time_problems) && P.res.time_problems.length > 0;
    const pick = (label, tw) => {
      const on = !open && (tw ? !!cur && cur.start === tw.start && cur.end === tw.end : !cur);
      const b = h("button", { type: "button", class: "chip chip-sm", "aria-pressed": String(on), text: label });
      b.addEventListener("click", () => {
        if (!S.proposal || S.proposal.saving) return;
        r.time_window = tw ? { start: tw.start, end: tw.end } : null;
        S.proposal.timePicked = true;      // the time problems of the sentence (「夜班結束後」, 25點) are settled
        renderProposal();
      });
      return b;
    };
    const edit = h("button", { type: "button", class: "chip chip-sm chip-ghost", text: t("shift_edit") });
    edit.addEventListener("click", () => openShiftEditor());
    return h("div", { class: "chips shift-picks", role: "group", "aria-label": t("shift_picks") },
      ...list.map((s) => pick(`${shiftName(s)} ${s.start}–${s.end}`, s)), pick(t("any_time"), null), edit);
  }

  function shiftErr(e) {
    if (e && e.code === "settings_off") return t("shift_err_settings_off");
    if (e && e.code === "invalid_shift") return t("shift_err_invalid", { detail: e.detail || "" });
    return camErr(e);
  }

  // The shifts' times (PUT /api/shifts, the whole list; names and ids stay as they are).  No rebuild: the server reads
  // them when it needs them.
  async function openShiftEditor() {
    if (await needsLogin(true)) { loginThen(openShiftEditor); return; }
    let res;
    try {
      res = await api("/api/shifts", { timeout: 6000 });
    } catch (e) {
      const text = shiftErr(e);
      if (text) toast(text, true);
      return;
    }
    const list = (res && Array.isArray(res.shifts) ? res.shifts : []).filter((s) => s && s.id);
    const blocked = res && res.saves_settings === false ? t("shift_err_settings_off") : "";
    const msg = h("div", { class: "cam-row-msg", role: "status", "aria-live": "polite" });
    const rows = list.map((s) => {
      const time = (key, value) => h("input", { class: "field-input", type: "time", value: String(value || ""),
        "aria-label": `${shiftName(s)} ${t(key)}`, disabled: !!blocked });
      const start = time("shift_start", s.start);
      const end = time("shift_end", s.end);
      return { s, start, end, node: h("div", { class: "shift-row" },
        h("span", { class: "shift-name", text: shiftName(s) }), start, h("span", { class: "muted", text: "–" }), end) };
    });
    const save = h("button", { type: "button", class: "btn btn-primary", text: t("cam_save") });
    let token = 0;
    save.addEventListener("click", async () => {
      msg.textContent = "";
      // the two mistakes this form can make, said in the page's language (the server's own reasons are English)
      const empty = rows.find((r) => !r.start.value || !r.end.value);
      const same = rows.find((r) => r.start.value && r.start.value === r.end.value);
      if (empty || same) {
        msg.textContent = `❌ ${t(empty ? "shift_err_time" : "shift_err_same_time", { name: shiftName((empty || same).s) })}`;
        return;
      }
      save.disabled = true;
      const body = { shifts: rows.map((r) => ({ id: r.s.id, name: r.s.name, start: r.start.value, end: r.end.value })) };
      try {
        const out = await api("/api/shifts", { method: "PUT", json: body, timeout: 15000 });
        S.shifts = out && Array.isArray(out.shifts) ? out : S.shifts;
        toast(t("shift_saved"));
        if (modalIsOpen(token)) closeModal();
        renderProposal();
        renderRules();
      } catch (e) {
        const text = shiftErr(e);
        if (modalIsOpen(token)) msg.textContent = text ? `❌ ${text}` : "";
        else if (text) toast(text, true);
      } finally {
        save.disabled = false;
      }
    });
    token = openModal({
      title: t("shift_title"),
      body: h("div", { class: "cam-manage" },
        blocked ? h("p", { class: "cam-note", text: blocked }) : null,
        res && res.error ? h("p", { class: "cam-note cam-warn", text: t("shift_err_config", { detail: String(res.error) }) }) : null,
        h("p", { class: "cam-note", text: t("shift_note") }),
        h("div", { class: "cam-list" }, ...rows.map((r) => r.node)),
        msg),
      actions: blocked ? [] : [save],
      size: "form",
    });
  }

  function ruleSummary(r) {
    const parts = [whatText(r), whereText(r), whenText(r)];
    if (isNum(r.min_duration_s)) parts.push(t("hold_short", { s: fmtSec(r.min_duration_s) }));
    return parts.join(" · ");
  }

  // ------------------------------------------------------------------ rules list
  function renderRules() {
    if (S.wizRules) S.wizRules();     // the wizard's rule count (B8)
    const ul = $("rules");
    const enabled = S.rules.filter((r) => r.enabled !== false).length;
    setText("rulesMeta", S.rules.length ? t("rules_meta", { on: enabled, n: S.rules.length }) : "");
    if (!S.rules.length) {
      ul.replaceChildren(h("li", { class: "rules-empty", text: S.rulesLoaded ? t("rules_empty") : "" }));
      return;
    }
    const items = S.rules.slice().sort((a, b) => (numOr(b.created_at, 0)) - (numOr(a.created_at, 0)));
    ul.replaceChildren(...items.map((r) => ruleItem(r)));
  }

  function ruleItem(r) {
    const on = r.enabled !== false;
    const name = r.name || whatText(r);
    const sw = h("button", {
      type: "button", class: "switch", role: "switch", "aria-checked": String(on),
      "aria-label": t("enable_rule", { name }),
    });
    sw.addEventListener("click", () => toggleRule(r, sw));
    const del = h("button", { type: "button", class: "icon-btn danger", "aria-label": t("delete_rule", { name }), title: t("delete") }, icon("trash"));
    del.addEventListener("click", () => deleteRule(r));
    // B12 (#39): low / medium / high, saved with the rule (the server rescales min_duration_s)
    const level = ["low", "medium", "high"].includes(r.sensitivity) ? r.sensitivity : "medium";
    const sens = h("div", { class: "seg seg-sm", role: "group", "aria-label": t("sens_label", { name }) });
    sens.append(...["low", "medium", "high"].map((lv) => {
      // warehouse mode: only the waiting time changes (the site detector already asks for more confidence)
      const tip = S.site && lv === "low" ? "sens_low_tip_site" : `sens_${lv}_tip`;
      const b = h("button", { type: "button", class: "seg-btn", "aria-pressed": String(level === lv),
        text: t(`sens_${lv}`), title: t(tip) });
      b.addEventListener("click", () => setSensitivity(r, lv, sens));
      return b;
    }));
    const item = h("li", { class: `rule sev-${sevKey(r.severity)}${on ? "" : " is-off"}${r.id === S.newRuleId ? " is-new" : ""}` },
      h("div", { class: "rule-main" },
        h("div", { class: "rule-name" }, h("span", { text: name, title: name }), sevChip(r.severity)),
        h("div", { class: "rule-sum", text: ruleSummary(r) }),
        r.source_text ? h("div", { class: "rule-src", text: `“${r.source_text}”`, title: r.source_text }) : null,
        h("div", { class: "rule-sens" }, h("span", { class: "rule-sens-label", text: t("sens") }), sens)),
      h("div", { class: "rule-ctl" }, sw, del));
    item.addEventListener("animationend", (e) => {
      if (e.animationName !== "glow") return;
      item.classList.remove("is-new");
      if (S.newRuleId === r.id) S.newRuleId = null;
    });
    return item;
  }

  async function toggleRule(r, sw) {
    const want = r.enabled === false;
    sw.disabled = true;
    sw.setAttribute("aria-checked", String(want));
    try {
      await api(`/api/rules/${encodeURIComponent(r.id)}`, { method: "PATCH", json: { enabled: want } });
      r.enabled = want;
      toast(want ? t("rule_on") : t("rule_off"));
    } catch (e) {
      sw.setAttribute("aria-checked", String(!want));
      toast(t("err_generic", { detail: e.detail || e.message }), true);
    } finally {
      sw.disabled = false;
      renderKpis();
      loadRules();
    }
  }

  async function setSensitivity(r, level, group) {
    if ((r.sensitivity || "medium") === level) return;
    group.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try {
      const res = await api(`/api/rules/${encodeURIComponent(r.id)}`, { method: "PATCH", json: { sensitivity: level } });
      if (res && typeof res === "object") Object.assign(r, { sensitivity: res.sensitivity, min_duration_s: res.min_duration_s });
      toast(t("sens_set", { level: t(`sens_${level}`), s: fmtSec(r.min_duration_s) }));
    } catch (e) {
      if (!(e && e.status === 401)) toast(t("err_generic", { detail: e.detail || e.message }), true);
    } finally {
      renderRules();
      loadRules();
    }
  }

  async function deleteRule(r) {
    if (!window.confirm(t("confirm_delete", { name: r.name || r.id }))) return;
    try {
      await api(`/api/rules/${encodeURIComponent(r.id)}`, { method: "DELETE" });
      S.rules = S.rules.filter((x) => x.id !== r.id);
      renderRules();
      renderKpis();
      toast(t("deleted"));
    } catch (e) {
      toast(t("err_generic", { detail: e.detail || e.message }), true);
    } finally {
      loadRules();
    }
  }

  // ------------------------------------------------------------------ say a rule
  function setSayStatus(msg, kind) {
    const box = $("sayStatus");
    box.classList.toggle("is-error", kind === "error");
    box.replaceChildren();
    if (!msg) return;
    if (kind === "busy") box.append(h("span", { class: "spin", "aria-hidden": "true" }));
    box.append(h("span", { text: msg }));
  }

  function setBusy(busy) {
    S.busy = busy;
    $("ruleText").disabled = busy;
    $("parseBtn").disabled = busy;
    document.querySelectorAll("#examples .chip").forEach((c) => { c.disabled = busy; });
    updateMicUi();
  }

  async function submitText(raw) {
    const text = (raw || "").trim();
    if (!text || S.busy) return;
    setBusy(true);
    S.proposal = null;
    renderProposal();
    loadShifts();          // the card's quick picks follow a shift edit made on another dashboard
    setSayStatus(t("parsing"), "busy");
    try {
      const res = await api("/api/rules/parse", { method: "POST", json: { text }, timeout: 120000 });
      S.proposal = { text, res: res && typeof res === "object" ? res : {}, saving: false, error: "" };
      setSayStatus(S.heardNote);
    } catch (e) {
      setSayStatus(t("err_parse", { detail: e.detail || e.message }), "error");
    } finally {
      setBusy(false);
      renderProposal();
    }
  }

  function field(label, value) {
    return [h("dt", { text: label }), h("dd", null, value)];
  }

  function renderProposal() {
    const box = $("proposal");
    const P = S.proposal;
    $("examples").hidden = !!P;
    if (!P) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    const res = P.res || {};
    const r = res.rule && typeof res.rule === "object" ? res.rule : null;
    // B12: once the owner picks a time on the card, the problems that were only about the sentence's time are gone
    const timeProblems = P.timePicked && Array.isArray(res.time_problems) ? res.time_problems.map(String) : [];
    const problems = (Array.isArray(res.problems) ? res.problems : []).filter((p) => !timeProblems.includes(String(p)));
    const notes = Array.isArray(res.notes) ? res.notes : [];
    const parserKey = res.parser === "llm+check" ? "parser_llm" : res.parser === "rules" ? "parser_rules" : "parser_failed";
    box.className = `proposal${r ? "" : " is-failed"}`;

    const kids = [h("div", { class: "prop-head" },
      h("span", { class: "prop-kicker", text: r ? t("proposal_title") : t("proposal_failed") }),
      h("span", { class: `prop-parser${res.parser === "llm+check" ? " is-llm" : ""}`, title: t(`${parserKey}_tip`), text: t(parserKey) }),
      isNum(res.ms) && !chipHidden() ? h("span", { class: "prop-ms", text: fmtMs(res.ms) }) : null)];

    if (r) {
      const cover = coverText(r);
      const where = h("div", null, whereText(r),
        cover.text ? h("div", { class: "muted", style: cover.bad ? "color: var(--critical-hi)" : null, text: cover.text }) : null);
      const fields = [
        ...field(t("f_watch"), whatText(r)),
        ...field(t("f_where"), where),
        ...field(t("f_when"), h("div", null, whenText(r), P.saving ? null : shiftPicks(r))),
      ];
      if (isNum(r.min_duration_s)) fields.push(...field(t("f_hold"), t("hold_s", { s: fmtSec(r.min_duration_s) })));
      fields.push(...field(t("f_severity"), sevChip(r.severity)));
      if (r.message) fields.push(...field(t("f_message"), `“${r.message}”`));
      if (isNum(r.cooldown_s)) fields.push(...field(t("f_repeat"), t("cooldown_s", { s: fmtNumber(r.cooldown_s) })));
      kids.push(h("div", { class: "prop-name", text: r.name || whatText(r) }), h("dl", { class: "prop-fields" }, fields));
    } else {
      kids.push(h("div", { class: "prop-name", text: `“${P.text}”` }));
    }

    if (problems.length) {
      kids.push(h("div", { class: "prop-problems", role: "alert" },
        h("strong", { text: t("problems") }),
        h("ul", null, problems.map((p) => h("li", { text: String(p) })))));
    }
    if (notes.length) {
      kids.push(h("details", { class: "prop-notes" },
        h("summary", { text: t("notes", { n: notes.length }) }),
        h("ul", null, notes.map((n) => h("li", { text: String(n) })))));
    }
    if (P.error) kids.push(h("div", { class: "prop-error", role: "alert", text: P.error }));

    // a rule whose scope matches no camera could never fire; the server refuses it too
    // res.ok is false exactly when there is no rule or a problem; the problems left after a picked time decide here
    const canActivate = !!r && (res.ok !== false || timeProblems.length > 0) && !problems.length && !coverText(r).bad;
    const actions = h("div", { class: "prop-actions" });
    if (r) {
      const go = h("button", { type: "button", class: "btn btn-go", disabled: !canActivate || P.saving },
        icon("check"), h("span", { text: P.saving ? t("saving") : t("activate") }));
      go.addEventListener("click", activateProposal);
      actions.append(go);
    }
    const cancel = h("button", { type: "button", class: "btn btn-ghost", text: r ? t("cancel") : t("dismiss"), disabled: P.saving });
    cancel.addEventListener("click", () => {
      S.proposal = null;
      renderProposal();
      $("ruleText").focus({ preventScroll: true });
    });
    actions.append(cancel);
    kids.push(actions);

    box.replaceChildren(...kids);
    box.hidden = false;
  }

  async function activateProposal() {
    const P = S.proposal;
    if (!P || !P.res || !P.res.rule || P.saving) return;
    P.saving = true;
    P.error = "";
    renderProposal();
    try {
      const saved = await api("/api/rules", { method: "POST", json: { rule: P.res.rule } });
      S.newRuleId = saved && saved.id ? saved.id : null;
      toast(t("activated", { name: (saved && saved.name) || P.res.rule.name || "" }));
      S.proposal = null;
      S.heardNote = "";
      $("ruleText").value = "";
      setSayStatus("");
      renderProposal();
      await loadRules();
    } catch (e) {
      if (S.proposal === P) {
        P.saving = false;
        P.error = e.detail || e.message;
        renderProposal();
      }
    }
  }

  // ------------------------------------------------------------------ microphone
  const R = {
    phase: "idle", mode: "hold", stream: null, rec: null, chunks: [], mime: "", t0: 0, dur: 0,
    ctx: null, raf: 0, timer: 0, level: 0, pressAt: 0, stopOnUp: false, stopWhenReady: false,
  };

  const micSupported = () => !!(window.isSecureContext !== false && navigator.mediaDevices
    && navigator.mediaDevices.getUserMedia && window.MediaRecorder);

  function pickMime() {
    const options = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];
    if (!window.MediaRecorder || !MediaRecorder.isTypeSupported) return "";
    return options.find((m) => MediaRecorder.isTypeSupported(m)) || "";
  }

  function extFor(mime) {
    if (/ogg/.test(mime)) return "ogg";
    if (/mp4|aac|m4a/.test(mime)) return "m4a";
    if (/wav/.test(mime)) return "wav";
    return "webm";
  }

  function updateMicUi() {
    const btn = $("micBtn");
    const rec = R.phase === "starting" || R.phase === "recording";
    const working = S.busy || R.phase === "stopping";
    btn.classList.toggle("is-rec", rec);
    btn.classList.toggle("is-busy", working && !rec);
    btn.setAttribute("aria-pressed", String(rec));
    btn.disabled = working && !rec;
    setText("micState", rec ? t("mic_rec") : working ? t("mic_wait") : t("mic_idle"));
    setText("micSub", rec ? (R.mode === "toggle" ? t("mic_rec_sub_toggle") : t("mic_rec_sub_hold"))
      : working ? t("mic_wait_sub") : t("mic_idle_sub"));
    const timer = $("micTimer");
    timer.classList.toggle("is-rec", rec);
    if (!rec) timer.textContent = "0:00";
  }

  function tickTimer() {
    const ms = performance.now() - R.t0;
    const s = Math.floor(ms / 1000);
    $("micTimer").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    if (ms >= MAX_REC_MS) stopRec();
  }

  function startLevel(stream) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    try {
      const ctx = new AC();
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 1024;
      ctx.createMediaStreamSource(stream).connect(analyser);
      const buf = new Uint8Array(analyser.fftSize);
      R.ctx = ctx;
      const btn = $("micBtn");
      const loop = () => {
        analyser.getByteTimeDomainData(buf);
        let sum = 0;
        for (let i = 0; i < buf.length; i++) {
          const x = (buf[i] - 128) / 128;
          sum += x * x;
        }
        const level = Math.min(1, Math.sqrt(sum / buf.length) * 5);
        R.level = 0.6 * R.level + 0.4 * level;
        btn.style.setProperty("--level", R.level.toFixed(3));
        R.raf = requestAnimationFrame(loop);
      };
      loop();
    } catch { /* level meter is cosmetic */ }
  }

  async function startRec(mode) {
    if (R.phase !== "idle" || S.busy) return;
    hushForMic();                                // a spoken alert must not end up in the recording (A18)
    if (!micSupported()) {
      setSayStatus(t("mic_unsupported"), "error");
      return;
    }
    R.phase = "starting";
    R.mode = mode;
    R.stopWhenReady = false;
    updateMicUi();
    setSayStatus("");
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
    } catch (e) {
      R.phase = "idle";
      updateMicUi();
      const denied = e && (e.name === "NotAllowedError" || e.name === "SecurityError");
      setSayStatus(denied ? t("mic_denied") : t("mic_error", { detail: (e && (e.message || e.name)) || e }), "error");
      return;
    }
    if (R.phase !== "starting") {
      stream.getTracks().forEach((tr) => tr.stop());
      return;
    }
    const mime = pickMime();
    let rec;
    try {
      rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    } catch (e) {
      stream.getTracks().forEach((tr) => tr.stop());
      R.phase = "idle";
      updateMicUi();
      setSayStatus(t("mic_error", { detail: (e && e.message) || e }), "error");
      return;
    }
    R.stream = stream;
    R.rec = rec;
    R.chunks = [];
    R.mime = rec.mimeType || mime || "audio/webm";
    rec.addEventListener("dataavailable", (e) => { if (e.data && e.data.size) R.chunks.push(e.data); });
    rec.addEventListener("stop", onRecStop, { once: true });
    rec.start(250);
    R.t0 = performance.now();
    R.phase = "recording";
    startLevel(stream);
    clearInterval(R.timer);
    R.timer = setInterval(tickTimer, 200);
    updateMicUi();
    if (R.stopWhenReady) stopRec();
  }

  function stopRec() {
    if (R.phase === "starting") { R.stopWhenReady = true; return; }
    if (R.phase !== "recording") return;
    R.phase = "stopping";
    R.dur = performance.now() - R.t0;
    updateMicUi();
    try {
      R.rec.stop();
    } catch {
      onRecStop();
    }
  }

  function releaseMic() {
    clearInterval(R.timer);
    cancelAnimationFrame(R.raf);
    if (R.stream) R.stream.getTracks().forEach((tr) => tr.stop());
    if (R.ctx) R.ctx.close().catch(() => {});
    R.stream = null;
    R.rec = null;
    R.ctx = null;
    R.level = 0;
    $("micBtn").style.setProperty("--level", "0");
  }

  async function onRecStop() {
    if (R.phase !== "stopping") return;
    const chunks = R.chunks;
    const mime = R.mime;
    const dur = R.dur;
    R.chunks = [];
    releaseMic();
    R.phase = "idle";
    updateMicUi();
    if (dur < MIN_REC_MS || !chunks.length) {
      setSayStatus(t("mic_short"), "error");
      return;
    }
    await transcribe(new Blob(chunks, { type: mime }), mime);
  }

  async function transcribe(blob, mime) {
    setBusy(true);
    S.proposal = null;
    renderProposal();
    setSayStatus(t("transcribing"), "busy");
    const form = new FormData();
    form.append("audio", blob, `speech.${extFor(mime)}`);
    form.append("lang", lang); // decode in the UI language instead of the server default
    let text = "";
    try {
      const res = await api("/api/asr", { method: "POST", form, timeout: 180000 });
      text = String((res && res.text) || "").trim();
      if (!text) {
        setSayStatus(t("asr_empty"), "error");
        return;
      }
      $("ruleText").value = text;
      S.heardNote = chipHidden() ? t("heard_nochip", { device: res.device || "?" })
        : t("heard", { ms: fmtMs(res.ms), device: res.device || "?" });
    } catch (e) {
      setSayStatus(e.status === 503 ? t("asr_busy", { detail: e.detail }) : t("err_asr", { detail: e.detail || e.message }), "error");
      return;
    } finally {
      setBusy(false);
    }
    await submitText(text);
  }

  // B10 (#37, D5): the browser gives a page over plain http on the LAN no microphone (getUserMedia needs localhost or
  // HTTPS), so spoken rules are for the SayGuard PC: there the mic shows, elsewhere a note in its place.  Typing a rule
  // works anywhere.  The wizard's rules step borrows this same card, so the same holds there.
  const micHere = () => !!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia);

  function bindMic() {
    const btn = $("micBtn");
    const here = micHere();
    btn.closest(".mic-row").hidden = !here;
    $("micOff").hidden = here;
    if (!here) return;
    btn.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || btn.disabled) return;
      e.preventDefault();
      try { btn.setPointerCapture(e.pointerId); } catch { /* not capturable */ }
      R.pressAt = performance.now();
      if (R.phase === "recording" || R.phase === "starting") {
        R.stopOnUp = true;
        return;
      }
      R.stopOnUp = false;
      startRec("hold");
    });
    btn.addEventListener("pointerup", () => {
      if (R.stopOnUp) {
        R.stopOnUp = false;
        stopRec();
        return;
      }
      const held = performance.now() - R.pressAt;
      if (R.phase !== "recording" && R.phase !== "starting") return;
      if (held >= HOLD_MS) stopRec();
      else {
        R.mode = "toggle"; // a short click keeps recording until the next click
        updateMicUi();
      }
    });
    btn.addEventListener("pointercancel", () => {
      if (R.mode === "hold") stopRec();
    });
    btn.addEventListener("keydown", (e) => {
      if ((e.key === " " || e.key === "Enter") && !e.repeat) {
        e.preventDefault();
        if (R.phase === "recording" || R.phase === "starting") stopRec();
        else startRec("toggle");
      }
    });
    btn.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  // ------------------------------------------------------------------ modal
  const modal = $("modal");
  let modalToken = 0;
  let modalOnClose = null;
  let modalReturn = null;

  function openModal({ title, body, actions = [], narrow = false, size = "", onClose = null }) {
    closeModal();
    modalToken += 1;
    $("modalTitle").textContent = title || "";
    $("modalActions").replaceChildren(...actions);
    $("modalBody").replaceChildren(body);
    const dialog = modal.querySelector(".modal-dialog");
    dialog.classList.toggle("is-narrow", narrow);
    dialog.classList.toggle("is-form", size === "form");       // the camera dialogs
    modalReturn = document.activeElement;
    modalOnClose = onClose;
    modal.hidden = false;
    $("modalClose").focus({ preventScroll: true });
    return modalToken;
  }

  const modalIsOpen = (token) => !modal.hidden && token === modalToken;

  function closeModal() {
    if (modal.hidden) return;
    modal.hidden = true;
    const fn = modalOnClose;
    modalOnClose = null;
    if (fn) { try { fn(); } catch { /* ignore */ } }
    $("modalBody").replaceChildren();
    $("modalActions").replaceChildren();
    if (modalReturn && document.contains(modalReturn) && modalReturn.focus) modalReturn.focus({ preventScroll: true });
    modalReturn = null;
  }

  function trapFocus(e) {
    const focusables = [...modal.querySelectorAll("button, [href], input, select, textarea, summary, [tabindex]:not([tabindex='-1'])")]
      .filter((el) => !el.disabled && el.offsetParent !== null);
    if (!focusables.length) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }

  function detailList(rows) {
    return h("dl", { class: "detail" }, rows.filter(Boolean).flatMap(([k, v]) => [h("dt", { text: k }), h("dd", null, v)]));
  }

  // ------------------------------------------------------------------ camera view
  function viewStat(label) {
    const b = h("b", null, "–");
    const box = h("div", { class: "view-stat" }, b, h("span", { text: label }));
    return { box, b };
  }

  // Copy frames from the tile instead of opening another stream (connection budget); returns stop().
  // The tile is looked up by id on every frame: a config change can build the wall again.
  function mirrorTile(id, canvas) {
    const ctx = canvas.getContext("2d");
    let raf = 0;
    let last = 0;
    const draw = (ts) => {
      raf = requestAnimationFrame(draw);
      if (ts - last < 50) return;
      last = ts;
      const T = tiles.get(id);
      const img = T && T.img;
      if (!img || !img.naturalWidth) return;
      if (canvas.width !== img.naturalWidth || canvas.height !== img.naturalHeight) {
        canvas.width = img.naturalWidth;
        canvas.height = img.naturalHeight;
      }
      try { ctx.drawImage(img, 0, 0); } catch { /* frame not decodable yet */ }
    };
    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }

  function openCamera(id) {
    const T = tiles.get(id);
    const cam = S.camMap.get(id);
    if (!T || !cam) return;
    const canvas = h("canvas", { width: "640", height: "360", role: "img", "aria-label": cam.name || id });
    const sPeople = viewStat(t("people"));
    const sNohat = viewStat(t("no_helmet"));
    const sFps = viewStat(t("fps_unit").toUpperCase());
    const rulesUl = h("ul", { class: "view-list" });
    const alertsUl = h("ul", { class: "view-list" });
    const side = h("div", { class: "view-side" },
      h("div", { class: "view-stats" }, sPeople.box, sNohat.box, sFps.box),
      h("div", null, h("div", { class: "view-h", text: t("rules_here") }), rulesUl),
      h("div", null, h("div", { class: "view-h", text: t("recent_here") }), alertsUl));
    const body = h("div", { class: "view" }, h("div", { class: "view-media" }, canvas), side);
    const stop = mirrorTile(id, canvas);
    const title = () => {
      const now = S.camMap.get(id) || cam;
      return `${id.toUpperCase()} · ${now.name || ""} — ${zoneName(now.zone)}`;
    };

    const update = () => {
      setText("modalTitle", title());           // renamed or moved on this or another dashboard
      const c = (S.state && S.state.cameras && S.state.cameras[id]) || {};
      sPeople.b.textContent = isNum(c.people) ? String(c.people) : "–";
      sNohat.b.textContent = isNum(c.no_helmet) ? String(c.no_helmet) : "–";
      sNohat.box.classList.toggle("is-hot", (c.no_helmet || 0) > 0);
      sFps.box.hidden = chipHidden();
      sFps.b.textContent = isNum(c.fps) && !chipHidden() ? c.fps.toFixed(1) : "–";
      const rules = S.rules.filter((r) => r.enabled !== false && ruleAppliesTo(r, S.camMap.get(id) || cam));
      rulesUl.replaceChildren(...(rules.length
        ? rules.map((r) => h("li", null, h("div", { text: r.name || whatText(r) }), h("div", { class: "muted", text: ruleSummary(r) })))
        : [h("li", { class: "empty", text: t("none") })]));
      const seenHere = (e) => {
        const site = siteInfo(e);
        return e.cam_id === id || (!!site && site.cams.includes(id));
      };
      alertsUl.replaceChildren(...recentItems(S.events.filter(seenHere).slice(0, 4)));
    };
    openModal({
      title: title(),
      body,
      onClose: () => {
        stop();
        S.camModal = null;
      },
    });
    S.camModal = { id, update };
    update();
  }

  function recentItems(evs) {
    return evs.length
      ? evs.map((e) => h("li", { class: isSystem(e) ? "is-system" : null },
        h("div", { text: evTitle(e) }),
        h("div", { class: "muted", text: `${fmtTime(e.ts)} · ${evStatus(e)}` })))
      : [h("li", { class: "empty", text: t("none") })];
  }

  // ------------------------------------------------------------------ floor plan view
  function openMap() {
    const T = tiles.get(MAP_ID);
    if (!T || !S.site) return;
    const canvas = h("canvas", { width: "640", height: "360", role: "img", "aria-label": t("map_title") });
    const sUnique = viewStat(t("map_unique"));
    const sSum = viewStat(t("map_sum"));
    const sVeh = viewStat(t("vehicles"));
    const zonesUl = h("ul", { class: "view-list" });
    const alertsUl = h("ul", { class: "view-list" });
    const side = h("div", { class: "view-side" },
      h("div", { class: "view-stats" }, sUnique.box, sSum.box, sVeh.box),
      h("div", null, h("div", { class: "view-h", text: t("map_zones") }), zonesUl),
      h("div", null, h("div", { class: "view-h", text: t("map_recent") }), alertsUl));
    const body = h("div", { class: "view" }, h("div", { class: "view-media view-plan" }, canvas), side);
    const stop = mirrorTile(MAP_ID, canvas);

    const update = () => {
      const site = siteStatus() || {};
      const num = (v) => (isNum(v) ? String(v) : "–");
      sUnique.b.textContent = num(site.unique_people);
      sSum.b.textContent = num(site.camera_sum);
      sVeh.b.textContent = num(site.vehicles);
      const counts = site.zones && typeof site.zones === "object" ? site.zones : {};
      const ids = (Array.isArray(S.site.zones) ? S.site.zones : []).map((z) => z && z.id).filter(Boolean);
      for (const z of Object.keys(counts)) if (!ids.includes(z)) ids.push(z);
      zonesUl.replaceChildren(...(ids.length
        ? ids.map((z) => {
          const n = numOr(counts[z], 0);
          return h("li", { class: `zone-count${n > 0 ? " is-busy" : ""}` }, h("span", { text: zoneName(z) }), h("b", { text: String(n) }));
        })
        : [h("li", { class: "empty", text: t("none") })]));
      alertsUl.replaceChildren(...recentItems(S.events.slice(0, 4)));
    };
    update();
    openModal({
      title: S.site.name ? `${t("map_title")} — ${S.site.name}` : t("map_title"),
      body,
      onClose: () => {
        stop();
        S.camModal = null;
      },
    });
    S.camModal = { id: MAP_ID, update };
  }

  // ------------------------------------------------------------------ alert detail
  function openSystemEvent(ev) {
    const extra = ev.extra && typeof ev.extra === "object" ? ev.extra : {};
    const media = h("div", { class: "view-media is-system" }, icon(SYS_ICON[ev.rule_id] || "shield", "ico sys-ico"));
    const reason = ev.rule_id === "system_camera_offline" ? sysDetail(ev) : "";
    const camEvent = ev.rule_id === "system_camera_offline" || ev.rule_id === "system_camera_online";
    const note = (text) => h("div", { class: "muted", style: "margin-top:6px;color:var(--text-3);font-size:12.5px", text });
    const rows = [
      [t("ev_time"), fmtDateTime(ev.ts)],
      [t("ev_camera"), `${ev.cam_name || camName(ev.cam_id)} (${String(ev.cam_id || "").toUpperCase()})`],
      [t("ev_zone"), zoneName(ev.zone) || "–"],
      [t("ev_kind"), h("div", null, sysBadge(ev, false), note(t("sys_not_alert")), camEvent ? note(t("sys_offline_note")) : null)],
      [t("ev_severity"), sevChip(ev.severity)],
      reason ? [t("ev_reason"), reason] : null,
      isNum(extra.offline_s) ? [t("ev_offline_for"), fmtDur(extra.offline_s)] : null,
    ];
    const body = h("div", { class: "view" }, media, h("div", { class: "view-side" }, detailList(rows)));
    openModal({ title: sysTitle(ev), body });
  }

  function openEvent(id) {
    const ev = S.events.find((e) => e.id === id);
    if (!ev) return;
    if (isSystem(ev)) {
      openSystemEvent(ev);
      return;
    }
    const media = h("div", { class: "view-media" });
    if (ev.snapshot) {
      const img = h("img", { src: snapUrl(ev.id), alt: ev.message || ev.rule_name || "" });
      img.addEventListener("error", () => img.replaceWith(h("div", { class: "alerts-empty", style: "position:absolute;inset:0;border:0", text: t("snapshot_missing") })), { once: true });
      media.append(img);
    } else {
      media.append(h("div", { class: "alerts-empty", style: "position:absolute;inset:0;border:0", text: t("snapshot_missing") }));
    }
    const extra = ev.extra && typeof ev.extra === "object" ? ev.extra : {};
    const note = verdictNote(ev);
    const site = siteInfo(ev);
    const rows = [
      [t("ev_time"), fmtDateTime(ev.ts)],
      [t("ev_camera"), `${ev.cam_name || camName(ev.cam_id)} (${String(ev.cam_id || "").toUpperCase()})`],
      site && site.cams.length ? [t("ev_seen_by"), h("div", null, site.cams.map((c) => h("div", { text: camLabel(c) })))] : null,
      [t("ev_zone"), zoneName(ev.zone) || "–"],
      [t("ev_rule"), ev.rule_name || "–"],
      [t("ev_severity"), sevChip(ev.severity)],
      site && site.dist != null ? [t("ev_distance"), fmtDist(site.dist)] : null,
      site && site.world ? [t("ev_world"), `x ${site.world[0].toFixed(1)} m · y ${site.world[1].toFixed(1)} m`] : null,
      extra.detail ? [t("ev_detail"), detailText(extra.detail)] : null,
      extra.source_text ? [t("ev_spoken"), `“${extra.source_text}”`] : null,
      [t("ev_vlm"), h("div", null, verdictBadge(ev), note ? h("div", { class: "muted", style: "margin-top:6px;color:var(--text-3);font-size:12.5px", text: note }) : null)],
      ev.track_id != null && !site ? [t("ev_track"), String(ev.track_id)] : null,   // site worker ids are not shown
    ];
    const body = h("div", { class: "view" }, media, h("div", { class: "view-side" }, detailList(rows)));
    openModal({ title: ev.message || ev.rule_name || t("alert"), body });
  }

  // ------------------------------------------------------------------ report
  function openReport() {
    const body = h("div");
    const copyBtn = h("button", { type: "button", class: "btn btn-ghost", disabled: true }, icon("copy"), h("span", { text: t("copy") }));
    const regenBtn = h("button", { type: "button", class: "btn btn-ghost", disabled: true }, icon("refresh"), h("span", { text: t("regenerate") }));
    let markdown = "";
    let token = 0;
    const run = async () => {
      copyBtn.disabled = true;
      regenBtn.disabled = true;
      body.replaceChildren(h("div", { class: "report-loading" }, h("span", { class: "spin", "aria-hidden": "true" }), h("span", { text: t("report_loading") })));
      try {
        const res = await api("/api/report", { method: "POST", json: { lang, hours: 24 }, timeout: 240000 });
        if (!modalIsOpen(token)) return;
        markdown = String((res && res.markdown) || "");
        const content = h("div", { class: "md" });
        content.innerHTML = renderMarkdown(markdown); // renderMarkdown escapes all input first
        body.replaceChildren(
          h("div", { class: "report-meta", text: chipHidden() ? t("report_meta_nochip", { gen: (res && res.generator) || "?" })
            : t("report_meta", { gen: (res && res.generator) || "?", s: fmtMs(res && res.ms) }) }),
          content);
        copyBtn.disabled = !markdown;
      } catch (e) {
        if (!modalIsOpen(token)) return;
        body.replaceChildren(h("div", { class: "prop-error", role: "alert", text: t("err_report", { detail: e.detail || e.message }) }));
      } finally {
        regenBtn.disabled = false;
      }
    };
    copyBtn.addEventListener("click", async () => {
      toast((await copyText(markdown)) ? t("copied") : t("copy_failed"), false);
    });
    regenBtn.addEventListener("click", run);
    token = openModal({ title: t("report_title"), body, actions: [copyBtn, regenBtn], narrow: true });
    run();
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch { /* fall through */ }
    const ta = h("textarea", { style: "position:fixed;left:-9999px;top:0", "aria-hidden": "true" });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    ta.remove();
    return ok;
  }

  // ------------------------------------------------------------------ markdown
  function escapeHtml(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function mdInline(s) {
    return s
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+?)\*\*/g, "<strong>$1</strong>")
      .replace(/__([^_]+?)__/g, "<strong>$1</strong>")
      .replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\*)/g, "$1<em>$2</em>");
  }

  const splitRow = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
  const isTableSep = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line);
  const RE_UL = /^\s*[-*+]\s+(.*)$/;
  const RE_OL = /^\s*\d+[.)]\s+(.*)$/;
  const RE_H = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
  const RE_HR = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
  const RE_QUOTE = /^\s*&gt;\s?(.*)$/;

  function isBlockStart(line, next) {
    return RE_H.test(line) || RE_HR.test(line) || RE_UL.test(line) || RE_OL.test(line) || RE_QUOTE.test(line)
      || (line.includes("|") && next != null && isTableSep(next));
  }

  // Headings, bold/italic/code, bullet and numbered lists, tables, quotes, rules, paragraphs.
  function renderMarkdown(md) {
    const lines = escapeHtml(md || "").replace(/\r\n?/g, "\n").split("\n");
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      let m;
      if ((m = RE_H.exec(line))) {
        const level = m[1].length;
        out.push(`<h${level}>${mdInline(m[2])}</h${level}>`);
        i++;
        continue;
      }
      if (RE_HR.test(line)) { out.push("<hr>"); i++; continue; }
      if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        const head = splitRow(line);
        const align = splitRow(lines[i + 1]).map((c) => (/^:-+:$/.test(c) ? "center" : /-+:$/.test(c) ? "right" : ""));
        const cell = (tag, c, k) => `<${tag}${align[k] ? ` style="text-align:${align[k]}"` : ""}>${mdInline(c)}</${tag}>`;
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
          const cells = splitRow(lines[i]);
          rows.push(`<tr>${head.map((_, k) => cell("td", cells[k] || "", k)).join("")}</tr>`);
          i++;
        }
        out.push(`<div class="table-wrap"><table><thead><tr>${head.map((c, k) => cell("th", c, k)).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`);
        continue;
      }
      if (RE_UL.test(line) || RE_OL.test(line)) {
        const ordered = !RE_UL.test(line);
        const re = ordered ? RE_OL : RE_UL;
        const items = [];
        while (i < lines.length && (m = re.exec(lines[i]))) {
          let text = m[1];
          i++;
          while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !RE_UL.test(lines[i]) && !RE_OL.test(lines[i])) {
            text += ` ${lines[i].trim()}`;
            i++;
          }
          items.push(`<li>${mdInline(text)}</li>`);
        }
        const tag = ordered ? "ol" : "ul";
        out.push(`<${tag}>${items.join("")}</${tag}>`);
        continue;
      }
      if (RE_QUOTE.test(line)) {
        const parts = [];
        while (i < lines.length && (m = RE_QUOTE.exec(lines[i]))) { parts.push(m[1]); i++; }
        out.push(`<blockquote>${mdInline(parts.join(" "))}</blockquote>`);
        continue;
      }
      const para = [line.trim()];
      i++;
      while (i < lines.length && lines[i].trim() && !isBlockStart(lines[i], lines[i + 1])) {
        para.push(lines[i].trim());
        i++;
      }
      out.push(`<p>${mdInline(para.join(" "))}</p>`);
    }
    return out.join("\n");
  }

  // ------------------------------------------------------------------ system strip
  const sysItems = {};

  function buildSys() {
    const dl = $("sys");
    dl.replaceChildren();
    for (const key of ["detector", "ov", "vlm", "asr"]) {
      const dt = h("dt");
      const dot = h("span", { class: "state-dot", "aria-hidden": "true" });
      const main = h("span");
      const sub = h("span", { class: "muted" });
      const dd = h("dd", null, dot, main, sub);
      dl.append(h("div", { class: "sys-item" }, dt, dd));
      sysItems[key] = { dt, dd, dot, main, sub };
    }
  }

  function setSys(key, label, state, main, sub, title) {
    const it = sysItems[key];
    if (!it) return;
    if (it.dt.textContent !== label) it.dt.textContent = label;
    it.dot.className = `state-dot${state ? ` ${state}` : ""}`;
    if (it.main.textContent !== main) it.main.textContent = main;
    const subText = sub ? ` · ${sub}` : "";
    if (it.sub.textContent !== subText) it.sub.textContent = subText;
    if (title) it.dd.title = title;
    else it.dd.removeAttribute("title");
  }

  const stateName = (s) => (s ? t(`st_${s}`) : "–");
  const stateDot = (s) => (s === "ready" ? "ok" : s === "loading" ? "busy" : s === "unavailable" || s === "error" ? "bad" : "");

  function renderSys() {
    const st = S.state || {};
    const models = (S.config && S.config.models) || {};
    const stats = st.stats || {};

    const running = isNum(stats.frames_per_s) && stats.frames_per_s > 0;
    const det = st.detector || models.detector || "–";
    const noChip = chipHidden();     // B16: no time per batch, capacity or average time on the UGen300
    const batch = !noChip && isNum(stats.det_batch_ms) && stats.det_batch_ms > 0
      ? t("batch_info", { ms: fmt1(stats.det_batch_ms), cap: fmtInt(stats.det_capacity_fps) }) : "";
    const detState = st.detector_state || {};
    if (detState.error) setSys("detector", t("sys_detector"), "bad", t("detector_error"), det, String(detState.error));
    else setSys("detector", t("sys_detector"), running ? "ok" : "", det, batch, det);

    const ov = st.open_vocab || {};
    const classes = Array.isArray(ov.classes) ? ov.classes : [];
    if (ov.error) setSys("ov", t("sys_ov"), "bad", t("ov_error"), classes.join(", "), String(ov.error));
    else if (!classes.length) setSys("ov", t("sys_ov"), "", t("ov_none"), "", models.open_vocab || "");
    else if (ov.loaded) setSys("ov", t("sys_ov"), "ok", classes.join(", "), !noChip && isNum(ov.ms) && ov.ms > 0 ? `${Math.round(ov.ms)} ms` : "", models.open_vocab || "");
    else setSys("ov", t("sys_ov"), "busy", classes.join(", "), t("ov_loading"), models.open_vocab || "");

    const v = st.verifier || {};
    const vSub = [];
    if (!noChip && isNum(v.avg_ms) && v.avg_ms > 0) vSub.push(fmtMs(v.avg_ms));
    if (v.device) vSub.push(String(v.device));
    if (isNum(v.checked) && v.checked > 0) vSub.push(t("checked_n", { n: v.checked }));
    if (isNum(v.queue) && v.queue > 0) vSub.push(t("queue_n", { n: v.queue }));
    if (v.backend) vSub.unshift(String(v.backend));
    setSys("vlm", t("sys_vlm"), stateDot(v.state), stateName(v.state), vSub.join(" · "), v.reason || models.verifier || "");

    const a = st.asr || {};
    const aSub = [];
    if (a.device) aSub.push(String(a.device));
    if (!noChip && isNum(a.avg_ms) && a.avg_ms > 0) aSub.push(fmtMs(a.avg_ms));
    const aMain = a.state === "idle" || !a.state ? t("asr_idle") : stateName(a.state);
    setSys("asr", t("sys_asr"), stateDot(a.state), aMain, aSub.join(" · "), a.reason || models.asr || "");
    // the spoken-rule card names the speech model that asr.backend runs (Whisper, or SenseVoice on hailo_sensevoice)
    const pipe = document.querySelector('[data-i18n="say_pipeline"], [data-i18n="say_pipeline_sv"]');
    const pipeKey = a.backend === "hailo_sensevoice" ? "say_pipeline_sv" : "say_pipeline";
    if (pipe && pipe.dataset.i18n !== pipeKey) {
      pipe.dataset.i18n = pipeKey;
      pipe.textContent = t(pipeKey);
    }
  }

  // ------------------------------------------------------------------ toast, clock
  let toastTimer = 0;

  function toast(msg, isError = false) {
    const node = $("toast");
    node.textContent = msg;
    node.classList.toggle("is-error", !!isError);
    node.classList.add("is-on");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => node.classList.remove("is-on"), isError ? 5000 : 2600);
  }

  function renderClock() {
    const d = new Date();
    setText("clockTime", d.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }));
    setText("clockDate", d.toLocaleDateString(locale(), { weekday: "short", month: "short", day: "numeric" }));
  }

  function tickClock() {
    renderClock();
    setTimeout(tickClock, 1000 - (Date.now() % 1000) + 10);
  }

  // ------------------------------------------------------------------ language
  function applyStatic() {
    document.documentElement.lang = lang === "zh" ? "zh-Hant-TW" : "en";
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = el.dataset.i18n === "tagline" ? t("tagline", { n: S.config ? S.cams.length : 10 }) : t(el.dataset.i18n);
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => { el.placeholder = t(el.dataset.i18nPlaceholder); });
    document.querySelectorAll("[data-i18n-aria]").forEach((el) => { el.setAttribute("aria-label", t(el.dataset.i18nAria)); });
    // the language buttons only: a rule card's sensitivity buttons (B12) are .seg-btn too
    document.querySelectorAll(".seg-btn[data-lang]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.lang === lang)));
  }

  function setLang(next) {
    lang = next === "zh" ? "zh" : "en";
    store.set("sayguard.lang", lang);
    applyStatic();
    if (window.SayGuardStatus) window.SayGuardStatus.refresh();      // the light's tooltip is in the new language
    updateMicUi();
    renderWallLabels();
    renderGatePanel();
    renderKpis();
    renderWallState();
    renderSys();
    renderRules();
    renderAlerts();
    renderProposal();
    renderAlarmUi();
    if (S.heardNote && !S.busy) setSayStatus("");
    S.heardNote = "";
    renderClock();
    if (S.wiz && S.wiz.box.isConnected) S.wiz.relang();     // the setup wizard on the screen (B8)
    const wb = $("btnWizard");
    if (wb) markWizardButton(wb.classList.contains("has-todo"));     // its "not finished" title (B8)
    tell(langFns, lang);      // other packages' panels (SayGuard.onLang)
  }

  // ------------------------------------------------------------------ init
  // A login wakes loadConfig's wait between tries, so a page opened from the LAN before the login
  // loads at once (no reload: the start-up in init() carries on from where it waits)
  let configWake = null;
  let configWoken = false;
  function wakeConfig() {
    configWoken = true;
    if (configWake) configWake();
  }

  async function loadConfig() {
    for (let attempt = 0; ; attempt++) {
      try {
        const c = await api("/api/config", { timeout: 6000 });
        if (c && typeof c === "object") {
          applyConfig(c, true);
          setOffline(false);
          return;
        }
      } catch (e) {
        // 401: opened from the LAN and not logged in yet; the PIN prompt is open, and the login
        // wakes the wait below (onLoggedIn), so the next try loads with the new session
        if (attempt >= 1 && !(e && e.status === 401)) setOffline(true);
      }
      if (!configWoken) {
        await new Promise((res) => {
          configWake = res;
          setTimeout(res, Math.min(5000, 1000 * (attempt + 1)));
        });
      }
      configWake = null;
      configWoken = false;
    }
  }

  // /api/config at start-up (initial: init() then builds the page) and after every config_id change.
  // the example chips index.html starts with, for a configuration that has none of its own
  let defaultExamples = null;
  // an example written with Chinese characters is a Mandarin one
  const exampleLang = (s) => (/[\u3400-\u9fff\uf900-\ufaff]/.test(s) ? "zh" : "en");

  function applyConfig(c, initial = false) {
    S.config = c;
    if (initial && c.config_id) S.configId = c.config_id;
    S.site = c.site && typeof c.site === "object" ? c.site : null;
    S.cams = Array.isArray(c.cameras) ? c.cameras.filter((x) => x && x.id) : [];
    S.camMap = new Map(S.cams.map((x) => [x.id, x]));
    setText("siteName", c.site_name || (S.site && S.site.name) || "—");
    document.querySelectorAll('[data-i18n="tagline"]').forEach((el) => {
      el.textContent = t("tagline", { n: S.cams.length });       // 0 too, once the cameras are known
    });
    // the configuration's example rules (site mode speaks of floor zones and forklifts, not hard hats); one
    // without any gets index.html's back, not the examples of the configuration before it
    const chips = $("examples").querySelector(".chips");
    if (!defaultExamples) defaultExamples = [...chips.querySelectorAll(".chip")].map((x) => x.textContent);
    const examples = Array.isArray(c.examples) && c.examples.length ? c.examples.map(String) : defaultExamples;
    // disabled while a rule is being parsed (setBusy), as the chips they replace were.  Each chip says its
    // language: the setup wizard shows only the page language's (style.css, .wiz-say); the sidebar shows all,
    // because a Mandarin rule typed in English mode works the same (docs/DEMO_SCRIPT.md)
    chips.replaceChildren(...examples.map((x) => h("button", { type: "button", class: "chip", text: x, disabled: !!S.busy })));
    chips.querySelectorAll(".chip").forEach((b) => { b.dataset.exLang = exampleLang(b.textContent); });
    $("kSiteBox").hidden = !S.site;
    $("kpis").classList.toggle("has-site", !!S.site);
    renderCamTools();
    if (initial) return;
    // in place: the wall (a rename or another zone keeps every tile streaming; a camera added or deleted builds
    // the wall again, and every tile reconnects once), the floor plan, the KPIs, the rule list and a draft's
    // camera coverage, the alarm's camera names, the wizard's camera count; an open camera view follows or closes
    syncWall();
    renderKpis();
    renderWallState();
    renderSys();
    renderRules();
    renderProposal();
    renderAlarmUi();
    if (S.camModal) {
      if (S.camModal.id === MAP_ID ? !S.site : !S.camMap.has(S.camModal.id)) closeModal();
      else S.camModal.update();
    }
    if (S.camManage) S.camManage.changed();
    if (S.wizCams) S.wizCams();
    // only now: a redraw that threw leaves the old config_id, so the next poll fetches and redraws again
    if (c.config_id) S.configId = c.config_id;
  }

  // Coalesced: polls that see the new config_id while the fetch runs ask for one more run at most.
  const refreshConfig = makeLoader(async () => {
    try {
      const c = await api("/api/config", { timeout: 6000 });
      if (c && typeof c === "object") applyConfig(c);
    } catch (e) {      // the next poll still sees another config_id and tries again
      if (!(e instanceof ApiError)) {
        // a redraw that throws would throw again on every poll (and rebuild the wall each time): wait a while
        console.error("redrawing after a configuration change failed", e);
        S.configRetryAt = Date.now() + 30000;
      }
    }
  });

  // ------------------------------------------------------------------ cameras: add, rename, move, delete (B6)
  // One form for the "Add camera" dialog and the wizard's step 2: brand -> address, user, password,
  // channel -> test (a picture, or which of three things went wrong) -> name and zone -> add (B4's
  // POST /api/cameras, which saves the camera and applies it; the tile then appears through the
  // config_id change).  Every text goes through t(); error answers are translated by their code.
  let camTemplates = null;
  let camFormSeq = 0;

  // the brand list; camTemplatesNeedLogin when it answered 401 (B5: from the LAN before the PIN login), when the PIN
  // prompt is open and "network error" would be wrong
  let camTemplatesNeedLogin = false;

  async function loadTemplates() {
    if (!camTemplates) {
      try {
        const list = await api("/api/cameras/templates");
        camTemplates = Array.isArray(list) ? list.filter((x) => x && typeof x.id === "string") : null;
        camTemplatesNeedLogin = false;
      } catch (e) {
        camTemplates = null;
        camTemplatesNeedLogin = !!(e && e.status === 401);
      }
    }
    return camTemplates || [];
  }

  // why the dashboard cannot save cameras here, or "" (POST answers 409 settings_off / site_mode then)
  function camSaveBlock() {
    if (S.config && S.config.saves_settings === false) return t("cam_err_settings_off");
    if (S.site) return t("cam_err_site_mode");
    return "";
  }

  const hasText = (key) => Object.prototype.hasOwnProperty.call(I18N.en, key);
  const DELETE_SURE_MIN_MS = 500;     // a camera's "Delete?" counts only a click this long after it showed

  // An error answer (ApiError) as the owner reads it: the translation of its code when there is one (the
  // server's messages are English), else the server's text.  "" for a 401: the request needed a login (B5), and
  // the PIN prompt that opens says so; nothing of it stays on the form once the owner has logged in.
  function camErr(e) {
    if (e && e.status === 401) return "";
    const key = e && e.code ? `cam_err_${e.code}` : "";
    if (key && hasText(key)) return t(key, { detail: e.detail || "" });
    return (e && (e.detail || e.message)) || t("err_server");
  }

  // Whether a form is on the screen: still in the page (the dialog empties its body when it closes, the wizard's
  // next step replaces the form) and not hidden (the wizard's window only hides when it closes).
  const onScreen = (el) => el.isConnected && el.getClientRects().length > 0;

  // Where a failed camera request says so: on its own form (`show`) while that is still on the screen, else as
  // a toast, so a failure after the dialog was closed (Esc while adding) or the wizard moved on is not lost.
  function camFail(e, visible, show) {
    const text = camErr(e);
    if (!text) { if (visible) show(""); return; }
    if (visible) show(`❌ ${text}`);
    else toast(text, true);
  }

  // A failed test (200 with ok false): unreachable, bad_credentials or no_video (hint not_found)
  function testFailText(d) {
    const key = [d.hint ? `cam_err_${d.hint}` : "", `cam_err_${d.code}`].find((k) => k && hasText(k));
    return key ? t(key) : String(d.message || d.error || t("err_server"));
  }

  const brandName = (tm) => (hasText(`brand_${tm.id}`) ? t(`brand_${tm.id}`) : String(tm.name || tm.id));

  function zoneOptions(select, current) {
    const zones = (S.config && S.config.zones && typeof S.config.zones === "object") ? Object.keys(S.config.zones) : [];
    if (current && !zones.includes(current)) zones.push(current);
    select.replaceChildren(...zones.map((z) => h("option", { value: z, text: zoneName(z) })));
    if (current) select.value = current;
    return zones.length;
  }

  function cameraForm({ onAdded = null, keepOpen = false } = {}) {
    const uid = `camf${++camFormSeq}`;
    const templates = camTemplates || [];
    const labelled = (key, input, cls) => {
      input.id = `${uid}-${key}`;
      return h("div", { class: cls || null }, h("label", { class: "field-label", for: input.id, text: t(key) }), input);
    };
    const selBrand = h("select", { class: "field-select" },
      templates.map((tm) => h("option", { value: tm.id, text: brandName(tm) })));
    const inpIp = h("input", { class: "field-input", autocomplete: "off", spellcheck: "false" });
    const inpPort = h("input", { class: "field-input", type: "number", value: "554", min: "1", max: "65535" });
    const inpChannel = h("input", { class: "field-input", type: "number", value: "1", min: "1", max: "64" });
    const inpUser = h("input", { class: "field-input", autocomplete: "off", spellcheck: "false", placeholder: t("cam_user_ph") });
    const inpPass = h("input", { class: "field-input", type: "password", autocomplete: "new-password", placeholder: t("cam_pass_ph") });
    const ipBox = labelled("cctv_ip", inpIp);
    const ipLabel = ipBox.querySelector("label");
    const portBox = labelled("cctv_port", inpPort);
    const channelBox = labelled("cctv_channel", inpChannel);
    const brandNote = h("div", { class: "field-label full-span cam-note" });
    const custom = () => selBrand.value === "custom";
    const applyBrand = () => {
      const key = `cam_note_${selBrand.value}`;
      brandNote.textContent = hasText(key) ? t(key) : "";
      ipLabel.textContent = t(custom() ? "cctv_url" : "cctv_ip");
      inpIp.placeholder = t(custom() ? "cam_url_ph" : "cam_ip_ph");
      portBox.hidden = custom();         // a custom URL carries its own port and has no channel
      channelBox.hidden = custom();
      btnScan.hidden = !multi();
    };

    const btnTest = h("button", { type: "button", class: "btn btn-secondary", text: t("cctv_test") });
    // B9 (#36): an NVR's channels.  The server checks the user name and password once (a wrong one stops there, so
    // repeated tries cannot lock the NVR's account), then lists the channels with a picture of each; the owner ticks
    // and names channels, and they are added with one call (POST /api/cameras/batch: saved and applied together).
    // Only for brands whose preset has a channel (not custom, Hanwha, VIVOTEK).
    const btnScan = h("button", { type: "button", class: "btn btn-secondary", text: t("cam_nvr_scan") });
    const nvrStatus = h("div", { class: "cam-preview-status full-span", role: "status", "aria-live": "polite", hidden: true });
    const nvrBox = h("div", { class: "nvr-scan full-span", hidden: true });
    const multi = () => {
      const tm = templates.find((x) => x.id === selBrand.value);
      return !!tm && String(tm.sub_stream_path || "").includes("{channel}");
    };
    // B15 (#43): the ONVIF cameras on this network (one WS-Discovery Probe, about 3 s), each with "Use", which fills in
    // its address with the likely brand's preset.  With the user name and password, "Get the ONVIF sub-stream" asks the
    // picked device for its lowest-resolution stream and fills it in as a custom URL.  Hikvision turns ONVIF off by
    // default from firmware v5.5.0, so the note says so, and finding nothing leads back to the brand presets.
    const btnOnvif = h("button", { type: "button", class: "btn btn-secondary", text: t("cam_onvif_find") });
    const btnOnvifStream = h("button", { type: "button", class: "btn btn-secondary", text: t("cam_onvif_stream"), hidden: true });
    const onvifStatus = h("div", { class: "cam-preview-status full-span", role: "status", "aria-live": "polite", hidden: true });
    const onvifList = h("div", { class: "onvif-list full-span", hidden: true });
    let onvifDevice = null;          // the device "Use" filled in: "Get the ONVIF sub-stream" asks this one
    // the server runs one probe at a time (409 probe_busy): the buttons that start one wait for the running one
    const probing = (on) => { for (const b of [btnTest, btnScan, btnOnvif, btnOnvifStream]) b.disabled = on; };
    const status = h("div", { class: "cam-preview-status full-span", role: "status", "aria-live": "polite", hidden: true });
    const previewEmpty = h("div", { class: "cam-preview-empty", text: t("cam_preview_empty") });
    const preview = h("div", { class: "cam-preview-container full-span" }, previewEmpty);
    const notes = h("div", { class: "field-label full-span cam-note" });

    const inpName = h("input", { class: "field-input", maxlength: "80", autocomplete: "off", placeholder: t("cam_name_ph") });
    const selZone = h("select", { class: "field-select" });
    zoneOptions(selZone, "");
    const btnAdd = h("button", { type: "button", class: "btn btn-primary", text: t("cam_add_btn") });
    const addMsg = h("div", { class: "cam-preview-status full-span", role: "status", "aria-live": "polite", hidden: true });
    const blocked = camSaveBlock();
    const saveBox = h("div", { class: "cctv-form-grid full-span cam-save", hidden: true },
      labelled("cam_name", inpName), labelled("cam_zone", selZone),
      blocked ? h("div", { class: "field-label full-span cam-note", text: blocked }) : null,
      h("div", { class: "full-span cam-actions" }, btnAdd), addMsg);
    btnAdd.disabled = !!blocked;

    const say = (node, text, kind) => {
      node.hidden = !text;
      node.className = `cam-preview-status full-span${kind ? ` ${kind}` : ""}`;
      node.replaceChildren();
      if (kind === "busy") node.append(h("span", { class: "spin", "aria-hidden": "true" }));
      if (text) node.append(h("span", { text }));
    };

    // A picture is shown only for the latest successful test of what is typed now: any change of a field
    // takes the picture, the "connected" line and the add step away (they no longer prove these settings
    // work), and the answer to a test sent before that change is dropped when it arrives.
    let testSeq = 0;
    let tested = false;
    const clearResult = () => {
      testSeq += 1;
      tested = false;
      preview.replaceChildren(previewEmpty);
      notes.textContent = "";
      say(status, "");
      say(addMsg, "");
      saveBox.hidden = true;
      say(nvrStatus, "");
      nvrBox.hidden = true;
      nvrBox.replaceChildren();
      preview.hidden = false;
    };
    for (const el of [inpIp, inpPort, inpChannel, inpUser, inpPass]) el.addEventListener("input", clearResult);
    selBrand.addEventListener("change", () => { applyBrand(); clearResult(); });

    const testBody = () => ({
      brand: selBrand.value,
      ip: inpIp.value.trim(),
      // a custom URL carries its own port and has no channel: their fields are hidden then, and what is left in
      // them from another brand is not sent (the save does not send them either)
      port: custom() ? 554 : (parseInt(inpPort.value, 10) || 554),
      user: inpUser.value,            // as typed: a space can be part of a credential
      password: inpPass.value,
      channel: custom() ? 1 : (parseInt(inpChannel.value, 10) || 1),
      stream: "sub",
    });

    btnTest.addEventListener("click", async () => {
      clearResult();
      const seq = testSeq;
      probing(true);
      say(status, t("cam_testing"), "busy");
      try {
        // a wrong address or password answers within seconds, a live stream in a few; the server's own
        // limits add up to about a minute at worst (docs/INTERFACES.md section 3)
        const d = await api("/api/cameras/test", { method: "POST", json: testBody(), timeout: 90000 });
        if (seq !== testSeq) return;          // the fields changed while it ran: stale
        if (d && d.ok) {
          say(status, t("cam_test_ok", { w: d.width, h: d.height, ms: fmtMs(d.latency_ms) }), "ok");
          if (d.snapshot_jpeg_b64) {
            preview.replaceChildren(h("img", { src: `data:image/jpeg;base64,${d.snapshot_jpeg_b64}`, alt: t("cctv_preview") }));
          }
          notes.replaceChildren(...[
            d.rtsp_url ? h("div", { text: t("cam_stream_url", { url: d.rtsp_url }) }) : null,
            d.snapshot_blurred ? h("div", { text: t("cam_blurred") }) : null,
            d.complete === false ? h("div", { class: "cam-warn", text: t("cam_incomplete") }) : null,
          ].filter(Boolean));
          tested = true;
          saveBox.hidden = false;
          if (!inpName.disabled) inpName.focus({ preventScroll: true });
        } else {
          say(status, `❌ ${testFailText(d || {})}`, "err");
        }
      } catch (e) {
        if (seq === testSeq) camFail(e, true, (text) => say(status, text, "err"));
      } finally {
        probing(false);
      }
    });

    // "5–8, 10" from [5, 6, 7, 8, 10]
    const ranges = (list) => {
      const out = [];
      for (const n of [...list].sort((a, b) => a - b)) {
        const last = out[out.length - 1];
        if (last && n === last[1] + 1) last[1] = n;
        else out.push([n, n]);
      }
      return out.map(([a, b]) => (a === b ? String(a) : `${a}–${b}`)).join(", ");
    };

    btnScan.addEventListener("click", async () => {
      clearResult();
      const seq = testSeq;
      const b = testBody();
      probing(true);
      say(nvrStatus, t("cam_nvr_scanning"), "busy");
      try {
        // the server's limits add up to about a minute and a half at worst (docs/INTERFACES.md section 3)
        const d = await api("/api/cameras/nvr-channels", { method: "POST", timeout: 150000,
          json: { brand: b.brand, ip: b.ip, port: b.port, user: b.user, password: b.password } });
        if (seq !== testSeq) return;          // the fields changed while it ran: stale
        if (!d || !d.ok) {
          const key = `cam_nvr_err_${d && d.code}`;
          say(nvrStatus, `❌ ${hasText(key) ? t(key) : String((d && d.message) || t("err_server"))}`, "err");
          return;
        }
        let saved = [];
        try {
          saved = await api("/api/cameras");     // only to mark the channels already added
        } catch (e) {
          saved = [];
        }
        if (seq !== testSeq) return;
        showChannels(d, b, Array.isArray(saved) ? saved : []);
      } catch (e) {
        if (seq === testSeq) camFail(e, true, (text) => say(nvrStatus, text, "err"));
      } finally {
        probing(false);
      }
    });

    // B15: find the ONVIF devices; "Use" on one fills in its address
    btnOnvif.addEventListener("click", async () => {
      onvifDevice = null;              // a new search: the earlier pick, its button and its messages go
      btnOnvifStream.hidden = true;
      clearResult();
      probing(true);
      onvifList.hidden = true;
      onvifList.replaceChildren();
      say(onvifStatus, t("cam_onvif_finding"), "busy");
      try {
        // the server collects answers for about 3 s
        const d = await api("/api/cameras/onvif-discover", { method: "POST", json: {}, timeout: 30000 });
        showOnvifDevices(Array.isArray(d && d.devices) ? d.devices.filter((x) => x && x.ip) : [], !!(d && d.more));
      } catch (e) {
        camFail(e, onScreen(node), (text) => say(onvifStatus, text, "err"));
      } finally {
        probing(false);
      }
    });

    function showOnvifDevices(list, more) {
      if (!list.length) {
        // #43: nothing found leads back to the brand presets
        say(onvifStatus, t("cam_onvif_none"), "err");
        onvifList.replaceChildren(h("div", { class: "onvif-back" }, h("button", { type: "button", class: "btn btn-secondary",
          text: t("cam_onvif_to_brand"), onclick: () => { selBrand.focus(); selBrand.scrollIntoView({ block: "nearest" }); } })));
        onvifList.hidden = false;
        return;
      }
      say(onvifStatus, [t("cam_onvif_found", { n: list.length }), more ? t("cam_onvif_more", { n: list.length }) : ""]
        .filter(Boolean).join(" "), "ok");
      onvifList.replaceChildren(...list.map((dev) => {
        const tm = templates.find((x) => x.id === dev.brand && x.id !== "custom");
        const name = String(dev.name || "");
        const model = dev.model && !name.includes(String(dev.model)) ? String(dev.model) : "";
        const what = [tm ? t("cam_onvif_brand_guess", { brand: brandName(tm) }) : t("cam_onvif_brand_unknown"), name, model]
          .filter(Boolean).join(" · ");
        return h("div", { class: "onvif-dev" },
          h("span", { class: "onvif-dev-ip", text: String(dev.ip) }),
          h("span", { class: "onvif-dev-what", text: what }),
          h("button", { type: "button", class: "btn btn-secondary", text: t("cam_onvif_use"),
            "aria-label": t("cam_onvif_use_label", { ip: dev.ip }), onclick: () => useOnvifDevice(dev, tm) }));
      }));
      onvifList.hidden = false;
    }

    // A known brand: its preset with the device's address, so a test needs only the user name and password.  Brand
    // unknown: custom, whose URL comes from "Get the ONVIF sub-stream".
    function useOnvifDevice(dev, tm) {
      onvifDevice = dev;
      selBrand.value = tm ? tm.id : "custom";
      applyBrand();
      inpIp.value = tm ? String(dev.ip) : "";
      if (tm) inpPort.value = String(tm.default_port || 554);
      inpChannel.value = "1";
      clearResult();
      btnOnvifStream.hidden = false;
      say(status, tm ? t("cam_onvif_picked", { ip: dev.ip, brand: brandName(tm) }) : t("cam_onvif_picked_unknown", { ip: dev.ip }));
      inpUser.focus({ preventScroll: true });
    }

    // The picked device's lowest-resolution stream (GetProfiles, GetStreamUri), filled in as a custom URL to test.  The
    // user name and password go to that device only; a wrong one is tried once (the server stops there).
    btnOnvifStream.addEventListener("click", async () => {
      const dev = onvifDevice;
      if (!dev) return;
      clearResult();
      const seq = testSeq;
      probing(true);
      say(status, t("cam_onvif_streaming"), "busy");
      try {
        // the server starts nothing after 20 s
        const d = await api("/api/cameras/onvif-stream", { method: "POST", timeout: 60000,
          json: { xaddr: dev.xaddr, user: inpUser.value, password: inpPass.value } });
        if (seq !== testSeq || dev !== onvifDevice) return;      // a field changed, or another device was picked
        if (!d || !d.ok) {
          const key = `cam_onvif_err_${d && d.code}`;
          say(status, `❌ ${hasText(key) ? t(key) : String((d && d.message) || t("err_server"))}`, "err");
          return;
        }
        selBrand.value = "custom";
        applyBrand();
        inpIp.value = String(d.uri || "");
        clearResult();
        const size = d.width && d.height ? `${d.width}×${d.height}` : t("cam_onvif_size_unknown");
        say(status, t("cam_onvif_stream_ok", { profile: d.profile || "", size }), "ok");
      } catch (e) {
        if (seq === testSeq) camFail(e, onScreen(node), (text) => say(status, text, "err"));
      } finally {
        probing(false);
      }
    });

    // The channels with a picture, each to tick and name; those without, in one line by what they answered.  The
    // address and port are the server's (as a save stores them), so a channel saved before shows as added.
    function showChannels(d, b, saved) {
      const where = (brand, ip, port, ch) => `${brand}|${String(ip).toLowerCase()}|${port}|${ch}`;
      const have = new Set(saved.filter((c) => c && c.brand !== "custom").map((c) => where(c.brand, c.ip, c.port, c.channel)));
      const chans = Array.isArray(d.channels) ? d.channels : [];
      const up = chans.filter((c) => c && c.online);
      say(nvrStatus, up.length ? t("cam_nvr_found", { n: up.length, total: chans.length }) : t("cam_nvr_none"),
        up.length ? "ok" : "err");
      const rows = up.map((c) => {
        const n = String(c.channel).padStart(2, "0");      // "通道 01": not found inside "通道 10" by the rule parser
        const added = have.has(where(d.brand, d.ip, d.port, c.channel));
        const tick = h("input", { type: "checkbox", "aria-label": t("cam_nvr_tick", { n }), disabled: added || !!blocked });
        const name = h("input", { class: "field-input", maxlength: "80", autocomplete: "off", spellcheck: "false",
          value: t("cam_nvr_channel", { n }), "aria-label": t("cam_nvr_name_label", { n }), disabled: added || !!blocked });
        const pic = c.snapshot_jpeg_b64
          ? h("img", { src: `data:image/jpeg;base64,${c.snapshot_jpeg_b64}`, alt: t("cctv_preview") })
          : h("div", { class: "nvr-ch-nopic", text: t("cam_nvr_no_thumb") });
        const badge = h("span", { class: "nvr-ch-badge", text: t("cam_nvr_already"), hidden: !added });
        const card = h("div", { class: `nvr-ch${added ? " added" : ""}` },
          h("label", { class: "nvr-ch-pick" }, tick, pic),
          h("div", { class: "nvr-ch-meta" },
            h("span", { class: "nvr-ch-title", text: [t("cam_nvr_channel", { n }),
              c.width && c.height ? `${c.width}×${c.height}` : ""].filter(Boolean).join(" · ") }),
            badge, name));
        return { c, tick, name, badge, card };
      });
      const off = {};
      for (const c of chans.filter((x) => x && !x.online)) (off[c.code] = off[c.code] || []).push(c.channel);
      const offText = Object.entries(off).map(([code, list]) =>
        `${hasText(`cam_nvr_ch_${code}`) ? t(`cam_nvr_ch_${code}`) : code}: ${t("cam_channel_short", { n: ranges(list) })}`);
      const zone = h("select", { class: "field-select" });
      zone.id = `${uid}-nvrzone`;
      zoneOptions(zone, "");
      const btn = h("button", { type: "button", class: "btn btn-primary", text: t("cam_nvr_add_btn"),
        disabled: !!blocked || !rows.some((r) => !r.tick.disabled) });
      const msg = h("div", { class: "cam-preview-status full-span", role: "status", "aria-live": "polite", hidden: true });
      btn.addEventListener("click", async () => {
        const picked = rows.filter((r) => r.tick.checked && !r.tick.disabled);
        if (!picked.length) { say(msg, t("cam_nvr_add_none"), "err"); return; }
        const unnamed = picked.find((r) => !r.name.value.trim());
        if (unnamed) { say(msg, t("cam_nvr_name_needed"), "err"); unnamed.name.focus(); return; }
        const cams = picked.map((r) => {
          const cam = { name: r.name.value.trim(), zone: zone.value, brand: d.brand, ip: d.ip, port: d.port,
            channel: r.c.channel, stream: "sub", user: b.user };
          if (b.password) cam.password = b.password;
          return cam;
        });
        const seq = testSeq;
        btn.disabled = btnScan.disabled = btnTest.disabled = true;
        say(msg, t("cam_nvr_adding", { n: cams.length }), "busy");
        try {
          // one call: the server checks every camera first (none is saved when one is refused), then rebuilds once
          const res = await api("/api/cameras/batch", { method: "POST", json: { cameras: cams }, timeout: 120000 });
          const added = res && Array.isArray(res.cameras) ? res.cameras : [];
          toast(t("cam_nvr_added", { n: added.length }));
          refreshConfig();
          for (const r of picked) {
            r.tick.checked = false;
            r.tick.disabled = r.name.disabled = true;
            r.badge.hidden = false;
            r.card.classList.add("added");
          }
          say(msg, "");
          if (onAdded) for (const cam of added) onAdded(cam);
        } catch (e) {
          // the form may be gone by now: the dialog closed (Esc) or the wizard on its next step
          camFail(e, seq === testSeq && onScreen(node), (text) => say(msg, text, "err"));
        } finally {
          btn.disabled = !!blocked || !rows.some((r) => !r.tick.disabled);
          btnScan.disabled = btnTest.disabled = false;
        }
      });
      // (replaceChildren, unlike h(), would show a null as the text "null")
      nvrBox.replaceChildren(...[
        rows.length ? h("div", { class: "nvr-grid" }, rows.map((r) => r.card)) : null,
        offText.length ? h("div", { class: "field-label cam-note", text: offText.join(" · ") }) : null,
        rows.length ? h("div", { class: "nvr-foot" },
          h("div", null, h("label", { class: "field-label", for: zone.id, text: t("cam_nvr_zone") }), zone),
          btn) : null,
        rows.length && blocked ? h("div", { class: "field-label cam-note", text: blocked }) : null,
        msg].filter(Boolean));
      nvrBox.hidden = false;
      preview.hidden = true;           // "press Test connection for a picture": the channels have theirs
    }

    btnAdd.addEventListener("click", async () => {
      const name = inpName.value.trim();
      if (!tested) { say(addMsg, t("cam_test_first"), "err"); return; }
      if (!name) { say(addMsg, t("cam_name_needed"), "err"); inpName.focus(); return; }
      const b = testBody();
      const body = custom()
        ? { name, zone: selZone.value, brand: "custom", source: b.ip, user: b.user }
        : { name, zone: selZone.value, brand: b.brand, ip: b.ip, port: b.port, channel: b.channel, stream: "sub", user: b.user };
      if (b.password) body.password = b.password;
      const seq = testSeq;
      btnAdd.disabled = true;
      btnTest.disabled = true;
      say(addMsg, t("cam_adding"), "busy");
      try {
        // the server rebuilds the pipeline before it answers: models load again
        const cam = await api("/api/cameras", { method: "POST", json: body, timeout: 120000 });
        toast(t("cam_added", { name: (cam && cam.name) || name }));
        refreshConfig();
        if (keepOpen) reset();
        else say(addMsg, "");
        if (onAdded) onAdded(cam);
      } catch (e) {
        // the form may be gone by now: the dialog closed (Esc) or the wizard on its next step
        camFail(e, seq === testSeq && onScreen(node), (text) => say(addMsg, text, "err"));
      } finally {
        btnAdd.disabled = !!blocked;
        btnTest.disabled = false;
      }
    });

    const reset = () => {
      for (const el of [inpIp, inpUser, inpPass, inpName]) el.value = "";
      inpChannel.value = "1";
      onvifDevice = null;            // the found list stays, for the next camera
      btnOnvifStream.hidden = true;
      clearResult();
    };

    applyBrand();
    const node = h("div", { class: "cam-form" },
      h("div", { class: "cctv-form-grid" },
        h("div", { class: "full-span onvif-find" }, btnOnvif, h("span", { class: "cam-note", text: t("cam_onvif_note") })),
        onvifStatus,
        onvifList,
        labelled("cctv_brand", selBrand),
        ipBox,
        portBox,
        channelBox,
        labelled("cctv_user", inpUser),
        labelled("cctv_pass", inpPass),
        brandNote,
        h("div", { class: "full-span cam-actions" }, btnOnvifStream, btnScan, btnTest),
        status,
        nvrStatus,
        nvrBox,
        preview,
        notes,
        saveBox));
    if (!templates.length && !camTemplatesNeedLogin) say(status, t("err_network"), "err");   // 401: the PIN prompt
    return { node, focus: () => selBrand.focus({ preventScroll: true }) };
  }

  async function openAddCamera() {
    // not logged in: its test and its save would answer 401, whose PIN prompt would open over this dialog
    if (await needsLogin(true)) { loginThen(openAddCamera); return; }
    await loadTemplates();
    if (camTemplatesNeedLogin) return;     // the PIN prompt is open (B5); the button works again once logged in
    let token = 0;
    // only this dialog: the owner may have closed it while the camera was being added and opened something else
    const form = cameraForm({ onAdded: () => { if (modalIsOpen(token)) closeModal(); } });
    token = openModal({ title: t("cam_add_title"), body: form.node, size: "form" });
    form.focus();
  }

  // The saved list (GET /api/cameras: what local.yaml holds, also a camera that broke the last build and so
  // has no tile): rename, move to another zone, enter the password again (PATCH, the id stays), delete
  // (DELETE).  Changing the address is not here: delete the camera and add it again.
  async function openManageCameras() {
    if (await needsLogin(true)) { loginThen(openManageCameras); return; }     // as openAddCamera
    const list = h("div", { class: "cam-list" });
    const blocked = camSaveBlock();
    const note = h("p", { class: "cam-note", text: blocked, hidden: !blocked });
    const addBtn = h("button", { type: "button", class: "btn btn-primary", text: `＋ ${t("btn_add_camera")}` });
    addBtn.addEventListener("click", () => openAddCamera());
    let rows = [];
    // B12 (#39): the zone names, from /api/config (the names in force); a rename rebuilds and changes config_id
    const zoneList = h("div", { class: "cam-list" });
    let zoneRows = [];
    const fillZones = () => {
      const zones = S.config && S.config.zones && typeof S.config.zones === "object" ? Object.keys(S.config.zones) : [];
      zoneRows = zones.map((z) => zoneRow(z, !blocked));
      zoneList.replaceChildren(...zoneRows.map((r) => r.node));
    };
    const zonesBox = h("section", { class: "zone-names" },
      h("h3", { class: "zone-names-title", text: t("cam_zones_title") }),
      h("p", { class: "cam-note", text: t("cam_zones_note") }),
      zoneList);

    async function fill() {
      list.replaceChildren(h("div", { class: "cam-row-empty", text: t("cam_loading") }));
      let cams;
      try {
        cams = await api("/api/cameras");
      } catch (e) {
        const detail = camErr(e);       // "" for a 401: the PIN prompt is open
        list.replaceChildren(h("div", { class: `cam-row-empty${detail ? " err" : ""}`,
          text: detail ? t("cam_list_failed", { detail }) : "" }));
        return;
      }
      rows = (Array.isArray(cams) ? cams : []).filter((c) => c && c.id).map((c) => camRow(c, !blocked, fill));
      list.replaceChildren(...(rows.length ? rows.map((r) => r.node) : [h("div", { class: "cam-row-empty", text: t("cam_manage_empty") })]));
    }

    openModal({
      title: t("cam_manage_title"),
      body: h("div", { class: "cam-manage" }, note, list, zonesBox),
      actions: blocked ? [] : [addBtn],
      size: "form",
      onClose: () => { S.camManage = null; },
    });
    // another dashboard changed the list: show it, unless a row here has unsaved typing
    S.camManage = { changed: () => {
      if (!rows.some((r) => r.dirty())) fill();
      if (!zoneRows.some((r) => r.dirty())) fillZones();
    } };
    fill();
    fillZones();
  }

  // One zone's names (B12): PATCH /api/zones/{id} with the names that changed.  The id stays, so the cameras and
  // rules in the zone stay in it; the server rebuilds, and the new names reach every dashboard through config_id.
  function zoneRow(zid, canSave) {
    const names = (S.config && S.config.zones && S.config.zones[zid]) || {};
    const was = { zh: String(names.zh || ""), en: String(names.en || "") };
    const input = (lang) => h("input", { class: "field-input", value: was[lang], maxlength: "40", spellcheck: "false",
      "aria-label": `${t(`cam_zone_${lang}`)} (${zid})`, placeholder: t(`cam_zone_${lang}`) });
    const zh = input("zh");
    const en = input("en");
    const save = h("button", { type: "button", class: "btn btn-secondary", text: t("cam_save"), disabled: true });
    zh.disabled = en.disabled = !canSave;
    const msg = h("div", { class: "cam-row-msg", role: "status", "aria-live": "polite" });
    const edits = () => {
      const body = {};
      if (zh.value.trim() !== was.zh) body.zh = zh.value.trim();
      if (en.value.trim() !== was.en) body.en = en.value.trim();
      return body;
    };
    const dirty = () => Object.keys(edits()).length > 0;
    const changed = () => { save.disabled = !canSave || !dirty(); };
    zh.addEventListener("input", changed);
    en.addEventListener("input", changed);
    save.addEventListener("click", async () => {
      const body = edits();
      save.disabled = true;
      msg.textContent = "";
      try {
        const res = await api(`/api/zones/${encodeURIComponent(zid)}`, { method: "PATCH", json: body, timeout: 120000 });
        was.zh = String((res && res.zh) || ""); was.en = String((res && res.en) || "");
        zh.value = was.zh; en.value = was.en;
        toast(t("cam_zone_saved"));
        refreshConfig();
      } catch (e) {
        // a zone that is gone is not the camera form's "choose a zone from the list"
        const gone = e && e.code === "unknown_zone";
        if (gone && onScreen(node)) msg.textContent = `❌ ${t("cam_zone_gone")}`;
        else if (gone) toast(t("cam_zone_gone"), true);
        else camFail(e, onScreen(node), (text) => { msg.textContent = text; });
      } finally {
        changed();
      }
    });
    const node = h("div", { class: "cam-row zone-row" },
      h("span", { class: "cam-id", text: zid, title: zid }), zh, en, h("div", { class: "cam-row-btns" }, save), msg);
    return { node, dirty };
  }

  function camRow(cam, canSave, refill) {
    const name = h("input", { class: "field-input", value: cam.name || "", maxlength: "80", "aria-label": `${t("cam_name")} (${String(cam.id).toUpperCase()})` });
    const zone = h("select", { class: "field-select cam-zone", "aria-label": `${t("cam_zone")} (${String(cam.id).toUpperCase()})` });
    zoneOptions(zone, cam.zone || "");
    const save = h("button", { type: "button", class: "btn btn-secondary", text: t("cam_save"), disabled: true });
    const del = h("button", { type: "button", class: "btn btn-ghost cam-del", text: t("cam_delete"), disabled: !canSave });
    name.disabled = zone.disabled = !canSave;
    const brand = String(cam.brand || "custom");
    // a custom URL as saved is a template: its {user} / {password} places are shown as the masked ones are
    const where = brand === "custom"
      ? String(cam.source || "").replace(/\/\/[^/?#@]*\{(?:user|password)\}[^/?#@]*@/, "//***@").replace(/\{(?:user|password)\}/g, "***")
      : [hasText(`brand_${brand}`) ? t(`brand_${brand}`) : brand, `${cam.ip}:${cam.port}`, t("cam_channel_short", { n: cam.channel })].join(" · ");
    const msg = h("div", { class: "cam-row-msg", role: "status", "aria-live": "polite" });
    // a new password (the camera's was changed at the site, or this PC cannot read the stored one): PATCH keeps
    // the id, so the rules that name this camera keep covering it; empty leaves the stored password as it is.  Not
    // for a camera that plays a file from the config file: it has no password, and saving one would check its
    // source as a stream URL (invalid_url)
    const takesPassword = brand !== "custom" || /^(?:rtsps?|https?):\/\//i.test(String(cam.source || ""));
    const pass = h("input", { class: "field-input cam-pass", type: "password", autocomplete: "new-password",
      placeholder: t("cam_new_password_ph"), "aria-label": `${t("cctv_pass")} (${String(cam.id).toUpperCase()})` });
    pass.disabled = !canSave;
    // without the field its grid cell stays, empty, so Save and Delete stay in the last column as in the other rows
    const passCell = takesPassword ? pass : h("span", { class: "cam-pass cam-pass-none", "aria-hidden": "true" });
    const dirty = () => name.value.trim() !== (cam.name || "") || zone.value !== (cam.zone || "") || pass.value !== "";
    const changed = () => { save.disabled = !canSave || !dirty() || !name.value.trim(); };
    name.addEventListener("input", changed);
    zone.addEventListener("change", changed);
    pass.addEventListener("input", changed);

    save.addEventListener("click", async () => {
      save.disabled = del.disabled = true;
      msg.textContent = "";
      const body = { name: name.value.trim(), zone: zone.value };
      if (pass.value) body.password = pass.value;
      try {
        const res = await api(`/api/cameras/${encodeURIComponent(cam.id)}`, { method: "PATCH", json: body, timeout: 120000 });
        Object.assign(cam, { name: res.name, zone: res.zone });
        pass.value = "";
        toast(t("cam_saved"));
        refreshConfig();
        if (body.password) refill();       // the "password must be entered again" mark goes
      } catch (e) {
        // the list may be closed by now, or filled again after another dashboard's change
        camFail(e, onScreen(node), (text) => { msg.textContent = text; });
      } finally {
        del.disabled = !canSave;
        changed();
      }
    });

    // two clicks: the first asks (and says what deleting does), a second within a few seconds deletes.  A second
    // click within DELETE_SURE_MIN_MS is the other half of a double click, made before the question could be read:
    // it does not count
    let armed = 0;
    let armedAt = 0;
    // a key held down on the button repeats its click every few tens of milliseconds, past the half second: only a
    // key pressed again counts
    del.addEventListener("keydown", (e) => { if (e.repeat) e.preventDefault(); });
    del.addEventListener("click", async () => {
      if (armed && Date.now() - armedAt < DELETE_SURE_MIN_MS) return;
      if (!armed) {
        armedAt = Date.now();
        del.textContent = t("cam_delete_sure");
        del.classList.add("is-armed");
        msg.textContent = t("cam_confirm_delete", { name: cam.name || cam.id, id: String(cam.id).toUpperCase() });
        armed = setTimeout(() => {
          armed = 0;
          del.textContent = t("cam_delete");
          del.classList.remove("is-armed");
          msg.textContent = "";
        }, 6000);
        return;
      }
      clearTimeout(armed);
      armed = 0;
      del.classList.remove("is-armed");
      del.textContent = t("cam_delete");
      save.disabled = del.disabled = true;
      msg.textContent = "";
      try {
        await api(`/api/cameras/${encodeURIComponent(cam.id)}`, { method: "DELETE", timeout: 120000 });
        toast(t("cam_deleted", { name: cam.name || cam.id }));
        refreshConfig();
        refill();
      } catch (e) {
        camFail(e, onScreen(node), (text) => { msg.textContent = text; });
        del.disabled = !canSave;
        changed();
      }
    });

    const node = h("div", { class: "cam-row" },
      h("span", { class: "cam-id", text: String(cam.id).toUpperCase() }),
      name,
      zone,
      passCell,
      h("div", { class: "cam-row-btns" }, save, del),
      // the mark first: a long address is cut off at the end of the line, the mark must stay in sight
      h("div", { class: "cam-where", title: where },
        cam.needs_password ? h("span", { class: "cam-badge", text: t("cam_needs_password") }) : null,
        h("span", { text: where })),
      msg);
    return { node, dirty };
  }

  // B16 (#53): the cable to the cameras is down.  One click: the cameras with a local copy whose stream is down play
  // that copy (POST /api/cameras/local-copy); each goes back to its stream by itself once the stream delivers again.
  async function useLocalCopies() {
    const b = $("btnLocalCopy");
    if (!b || b.disabled) return;
    b.disabled = true;
    try {
      const res = (await api("/api/cameras/local-copy", { method: "POST" })) || {};
      const names = (ids) => ids.map((id) => (S.camMap.get(id) || {}).name || id).join(", ");
      const local = Array.isArray(res.local) ? res.local : [];
      const missing = Array.isArray(res.missing) ? res.missing : [];
      const said = [];
      if (local.length) said.push(t("local_copy_on", { n: local.length }));
      if (missing.length) said.push(t("local_copy_missing", { names: names(missing) }));
      toast(said.length ? said.join(" ") : t("local_copy_none"), missing.length > 0);
      schedulePoll(200);
    } catch (e) {
      if (e.status !== 401) toast(t("local_copy_failed", { detail: e.detail || e.message }), true);
    } finally {
      b.disabled = false;
    }
  }

  // The two buttons above the wall: shown once the config is known; a configuration that cannot save
  // cameras still opens them (the test works, and the dialog says why adding does not).
  function renderCamTools() {
    for (const id of ["btnAddCam", "btnManageCams"]) {
      const b = $(id);
      if (b) b.hidden = false;
    }
  }


  // ------------------------------------------------------------------ alarm sound (B3)
  // web/alarm.js decides which events ring and when the ringing stops, fed by its watch on
  // /api/events (in the web/alarm_watch.js worker), and makes the beep; this part owns the
  // AudioContext and draws the bar, the prompt and the mute button.  Browsers keep a page silent
  // until the user clicks or types on it, so the AudioContext made at load starts "suspended" and
  // a prompt asks for that click; any click or key on the page unlocks it too.
  const PAGE_OPENED_MS = Date.now();   // this browser's clock; S.skewMs turns it into server time
  const ALARM_WATCH_LATE_MS = 10000;   // no answer from the watch for this long: say the alarm is blind
  // Hard-hat alerts: ring at once until "Acknowledge", as #31 says (false), or follow the double-check
  // like the alert outputs (true; see web/alarm.js).  Lead decides on #31; also check the wizard's alarm step (5).
  const ALARM_FOLLOWS_DOUBLE_CHECK = false;
  let audioCtx = null;
  let alarm = null;                    // web/alarm.js's objects, made in bindAlarm()
  let alarmRelay = null;
  let alarmBeep = () => false;
  let alarmWatchSince = 0;             // Date.now() when the watch started; 0 = not yet
  let alarmSkewMs = null;              // server minus this browser, from the watch's answers (Date header)
  // The server's time for the alarm: /api/state's estimate once it has answered, else the watch's,
  // so the alarm does not depend on /api/state at all.
  const alarmNow = () => Date.now() + (S.state ? S.skewMs : (alarmSkewMs ?? 0));

  const audioSupported = () => !!(window.AudioContext || window.webkitAudioContext);
  const audioRunning = () => !!audioCtx && audioCtx.state === "running";

  function makeAudio() {
    if (audioCtx || !audioSupported()) return audioCtx;
    try {
      audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      audioCtx.onstatechange = () => {
        renderAlarmUi();
        if (alarm && alarm.ringing && audioRunning()) alarmBeep();   // unlocked while an alarm waits: ring now
      };
    } catch (e) {
      console.warn("Alarm sound unavailable", e);
      audioCtx = null;
    }
    return audioCtx;
  }

  // From a click or key handler: the only moment a browser lets a page start its sound.  -> Promise<bool>
  function unlockAudio() {
    const ctx = makeAudio();
    if (!ctx) return Promise.resolve(false);
    if (ctx.state === "running") return Promise.resolve(true);
    try {
      return ctx.resume().then(() => ctx.state === "running", () => false);
    } catch {
      return Promise.resolve(false);   // resume() throws on a closed context
    }
  }

  // Below the top bar, so the bar never covers the mute button or the other top-bar controls.  The dialogs open
  // below the dock (--alarm-dock-bottom, style.css .modal), so neither the bar nor the "click to enable" prompt
  // covers a dialog's title or its ✕ (B8: the wizard opens at once on a page nobody has clicked yet)
  function placeAlarmDock() {
    const dock = $("alarmDock");
    const top = document.querySelector(".topbar");
    if (!dock || !top) return;
    const shown = [...dock.children].some((el) => !el.hidden);
    if (shown) dock.style.top = `${Math.max(12, Math.round(top.getBoundingClientRect().bottom) + 8)}px`;
    document.documentElement.style.setProperty("--alarm-dock-bottom",
      shown ? `${Math.round(dock.getBoundingClientRect().bottom)}px` : "0px");
  }

  // The watch has had no answer for a while (server away or too busy): the alarm cannot see new events.
  function renderAlarmHealth() {
    const warn = $("alarmWarn");
    if (!warn || !alarmRelay || !alarmWatchSince) return;
    const blind = Date.now() - (alarmRelay.lastAnswer ?? alarmWatchSince) > ALARM_WATCH_LATE_MS;
    if (warn.hidden !== !blind) {
      warn.hidden = !blind;
      placeAlarmDock();
    }
  }

  function renderAlarmUi() {
    if (!alarm) return;
    const muted = alarm.muted;
    const pending = alarm.pending;
    const btn = $("btnAlarmSound");
    if (btn) {
      const key = muted ? "btn_alarm_muted" : "btn_alarm_sound";   // data-i18n: follows a language switch
      btn.className = `stage2-btn ${muted ? "" : "active"}`;
      btn.hidden = false;        // hidden in index.html until alarm.js has loaded
      btn.replaceChildren(muted ? "🔕 " : "🔔 ", h("span", { dataset: { i18n: key }, text: t(key) }));
    }
    const unlock = $("alarmUnlock");
    if (unlock) {
      const key = audioSupported() ? "alarm_unlock" : "alarm_unsupported";
      unlock.hidden = audioRunning();
      unlock.disabled = !audioSupported();
      unlock.replaceChildren("🔔 ", h("span", { dataset: { i18n: key }, text: t(key) }));
    }
    const bar = $("alarmBar");
    if (bar) {
      bar.hidden = !pending.length;
      if (pending.length) {
        const p = pending[0];
        const when = p.ts == null ? "" : new Date(p.ts * 1000).toLocaleTimeString(locale(),
          { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
        // a system event's title in this page's language: from the event list, or (before the list has it)
        // from the rule id the alarm kept
        const ev = S.events.find((e) => e.id === p.id) || (p.rule ? { rule_id: p.rule, message: p.title } : null);
        const title = ev && isSystem(ev) ? sysTitle(ev) : p.title;
        setText("alarmText", [when, title, p.cam ? camLabel(p.cam) : ""].filter(Boolean).join(" · "));
        setText("alarmMore", [pending.length > 1 ? t("alarm_more", { n: pending.length - 1 }) : "",
          muted ? t("alarm_muted_note") : ""].filter(Boolean).join(" "));
      }
    }
    renderAlarmHealth();
    placeAlarmDock();
    if (S.wizAlarm) S.wizAlarm();       // the wizard's sound switch follows the 🔔 button and other tabs (B8)
    queueAlarmSpeech();
  }

  // ------------------------------------------------------------------ spoken alerts (A18, #154)
  // What rings (web/alarm.js: the alarm's pending list) is also read out once, in this page's language, with the
  // browser's own voices (offline: Windows' Microsoft Yating / Hanhan / Zhiwei, Zira / David / Mark).  The door check
  // also says who was let in.  One at a time, in order; nothing while muted, nothing acknowledged before its turn,
  // nothing while the microphone records a spoken rule (it would end up in the recording: cut off, said again after).
  // Only alarms from the last minute: a page opened on old unacknowledged ones does not read them all out.
  const SPEAK_RECENT_MS = 60000;
  const SPEAK_QUEUE_MAX = 4;                 // a burst: the first ones, then "N more alerts"
  const SPOKEN_KEY = "sayguard.alarm.spoken";
  const speechOk = () => "speechSynthesis" in window && "SpeechSynthesisUtterance" in window;
  const spoken = new Set((() => {
    try { return JSON.parse(store.get(SPOKEN_KEY) || "[]"); } catch { return []; }
  })());
  const speakQueue = [];                     // {id, alarm (true: drop it once acknowledged), text}
  let speaking = null;

  function markSpoken(id) {
    spoken.add(id);
    store.set(SPOKEN_KEY, JSON.stringify([...spoken].slice(-300)));
  }

  // camera names are read better without the dash ("W09-05" is not "W09 minus 05")
  const spokenCam = (id) => camName(id).replace(/([0-9A-Za-z])-([0-9A-Za-z])/g, "$1 $2");

  function alarmText(p) {
    const ev = S.events.find((e) => e.id === p.id);
    const g = ev && ev.rule_type === "gate" && ev.extra && ev.extra.gate;
    if (g) {
      const name = (g.person && g.person.name) || "";
      if (g.kind === "gear") return t("speak_gate_gear", { name, g: (g.missing || []).map((m) => t(`gear_${m}`)).join(sep()) });
      return t("speak_gate_unknown");
    }
    const what = ev && isSystem(ev) ? sysTitle(ev) : p.title;
    return p.cam ? t("speak_alert", { cam: spokenCam(p.cam), what }) : what;
  }

  function queueSpeech(item) {
    if (!speechOk() || spoken.has(item.id) || speakQueue.some((q) => q.id === item.id)) return;
    markSpoken(item.id);
    speakQueue.push(item);
  }

  function queueAlarmSpeech() {
    if (!alarm || !speechOk()) return;
    const now = alarmNow();
    for (const p of alarm.pending.slice().reverse()) {          // oldest first
      if (spoken.has(p.id) || !isNum(p.ts) || now - p.ts * 1000 > SPEAK_RECENT_MS) continue;
      // a gate event says who and what is missing once the event list has it (the alarm's watch is a bit faster);
      // after 6 s without it, the alarm's own title is read
      if (String(p.rule || "").startsWith("gate_") && !S.events.some((e) => e.id === p.id)
          && now - p.ts * 1000 < 6000) continue;
      queueSpeech({ id: p.id, alarm: true, text: alarmText(p) });
    }
  }

  function speakGatePass(ev) {
    const g = ev.extra && ev.extra.gate;
    if (g && g.kind === "pass") queueSpeech({ id: ev.id, alarm: false, text: t("speak_gate_pass", { name: (g.person && g.person.name) || "" }) });
  }

  function pickVoice(zh) {
    const voices = window.speechSynthesis.getVoices();
    const fits = (v) => (zh ? /^zh[-_](TW|Hant)/i.test(v.lang) : /^en[-_]/i.test(v.lang));
    const local = voices.filter((v) => fits(v) && v.localService);        // the stage may have no internet
    for (const name of zh ? ["Yating", "Hanhan", "Zhiwei"] : ["Zira", "David", "Mark"]) {
      const v = local.find((x) => x.name.includes(name));
      if (v) return v;
    }
    return local[0] || voices.find(fits) || null;
  }

  function pumpSpeech() {
    if (!speechOk()) return;
    const synth = window.speechSynthesis;
    if (speaking) {
      const acked = speaking.alarm && alarm && !alarm.pending.some((p) => p.id === speaking.id);
      if (!alarm || alarm.muted || acked) {                      // muted or acknowledged while being read: stop
        speaking = null;
        synth.cancel();
      } else if (!synth.speaking && !synth.pending && performance.now() - speaking.at > 1500) {
        speaking = null;                                          // never started (no voice, sound not allowed)
      } else {
        return;
      }
    }
    if (!speakQueue.length || R.phase !== "idle") return;         // R.phase: recording a spoken rule
    if (synth.speaking || synth.pending) return;
    if (!alarm || alarm.muted) { speakQueue.length = 0; return; }
    if (navigator.userActivation && !navigator.userActivation.hasBeenActive) return;   // no click on the page yet
    const pendingIds = new Set(alarm.pending.map((p) => p.id));
    while (speakQueue.length && speakQueue[0].alarm && !pendingIds.has(speakQueue[0].id)) speakQueue.shift();  // acknowledged
    if (!speakQueue.length) return;
    let item = speakQueue.shift();
    if (speakQueue.length >= SPEAK_QUEUE_MAX) {                  // read this one, then sum up the rest
      const n = speakQueue.length;
      speakQueue.length = 0;
      item = { ...item, text: t("speak_then", { a: item.text, b: t("speak_more", { n }) }) };
    }
    const zh = /[㐀-鿿]/.test(item.text);
    const u = new SpeechSynthesisUtterance(item.text);
    u.lang = zh ? "zh-TW" : "en-US";
    const voice = pickVoice(zh);
    if (voice) u.voice = voice;
    u.rate = 1.05;
    speaking = { ...item, at: performance.now() };
    const mine = speaking;
    u.onend = u.onerror = () => { if (speaking === mine) speaking = null; };
    synth.speak(u);
  }

  // the microphone starts: stop reading, and read that one again after the recording
  function hushForMic() {
    if (!speechOk() || !speaking) return;
    const { at, ...item } = speaking;
    speakQueue.unshift(item);
    speaking = null;
    window.speechSynthesis.cancel();
  }

  // Started with the page.  A worker keeps looking while the page is hidden; without one the page
  // looks itself.  The relay hands each event over once, whichever of the two found it.  The
  // worker's answers carry the server's time, so the alarm needs nothing from /api/state.
  function startAlarmWatch() {
    if (!alarm || alarmWatchSince) return;
    alarmWatchSince = Date.now();
    alarmRelay = window.SayGuardAlarm.createRelay({ alarm, now: () => Date.now() });
    let onPage = false;
    const watchOnPage = () => {
      if (onPage) return;
      onPage = true;
      const watch = window.SayGuardAlarm.createWatch({
        fetchJson: (url) => api(url, { timeout: 5000 }),
        serverNow: alarmNow,
        quick: ALARM_FOLLOWS_DOUBLE_CHECK,
        onEvents: (events, unseen) => alarmRelay.onEvents(events, unseen),
      });
      watch.run((fn, ms) => setTimeout(fn, ms));
    };
    try {
      const worker = new Worker("/static/alarm_watch.js");
      worker.onmessage = (e) => {
        if (!e.data || !Array.isArray(e.data.events)) return;
        if (isNum(e.data.serverNow)) alarmSkewMs = e.data.serverNow - Date.now();
        alarmRelay.onEvents(e.data.events, e.data.unseen || []);
      };
      worker.onerror = (e) => {      // the worker could not start, or broke: watch from the page instead
        console.warn("alarm watch worker failed; watching from the page", e.message || e);
        if (e.preventDefault) e.preventDefault();
        worker.terminate();
        watchOnPage();
      };
      worker.postMessage({ start: true, quick: ALARM_FOLLOWS_DOUBLE_CHECK });
    } catch (e) {
      console.warn("no worker for the alarm watch; watching from the page", e);
      watchOnPage();
    }
  }

  function bindAlarm() {
    if (!window.SayGuardAlarm) {     // alarm.js did not load: say so, not a bell that never rings
      console.warn("alarm.js did not load: no alarm sound");
      const unlock = $("alarmUnlock");
      if (unlock) {
        unlock.replaceChildren("🔕 ", h("span", { dataset: { i18n: "alarm_failed" }, text: t("alarm_failed") }));
        unlock.disabled = true;
        unlock.hidden = false;
        placeAlarmDock();
      }
      return;
    }
    const A = window.SayGuardAlarm;
    alarmBeep = A.createBeeper({
      context: () => audioCtx,
      muted: () => !alarm || alarm.muted,
      clicked: () => (navigator.userActivation ? navigator.userActivation.hasBeenActive : false),
    });
    alarm = A.createAlarm({
      store,
      now: alarmNow,
      openedAt: () => PAGE_OPENED_MS + (alarmNow() - Date.now()),
      clock: () => performance.now(),
      followDoubleCheck: ALARM_FOLLOWS_DOUBLE_CHECK,
      beep: () => alarmBeep(),
      changed: renderAlarmUi,
    });
    if (speechOk()) {
      window.speechSynthesis.getVoices();        // the browser loads its voice list on the first ask
      setInterval(pumpSpeech, 250);
    }
    makeAudio();
    document.addEventListener("click", () => { unlockAudio(); }, true);    // capture: runs even if a handler stops the click
    document.addEventListener("keydown", () => { unlockAudio(); }, true);
    const unlock = $("alarmUnlock");
    if (unlock) {
      unlock.addEventListener("click", () => {
        unlockAudio().then((ok) => {
          renderAlarmUi();
          toast(t(!ok ? "alarm_unlock_failed" : alarm.muted ? "alarm_unlocked_muted" : "alarm_unlocked"), !ok);
        });
      });
    }
    const ack = $("alarmAck");
    if (ack) {
      ack.addEventListener("click", () => {
        const hadFocus = document.activeElement === ack;   // read before ack() hides the bar
        alarm.ack();
        const bell = $("btnAlarmSound");   // the bar is gone: keep the keyboard near the alarm controls
        if (hadFocus && bell && !bell.hidden) bell.focus();
      });
    }
    const btn = $("btnAlarmSound");
    if (btn) {
      btn.addEventListener("click", () => {
        alarm.setMuted(!alarm.muted);
        toast(t(alarm.muted ? "sound_off" : "sound_on"));
      });
    }
    window.addEventListener("storage", (e) => alarm.onStorage(e.key));   // another tab of this dashboard
    window.addEventListener("resize", placeAlarmDock);
    window.addEventListener("scroll", placeAlarmDock, { passive: true });
    const top = document.querySelector(".topbar");
    if (top && window.ResizeObserver) new ResizeObserver(placeAlarmDock).observe(top);   // "Reconnecting…" can wrap it
    setInterval(renderAlarmHealth, 1000);
    alarm.sync();
    startAlarmWatch();
  }

  // ------------------------------------------------------------------ Stage II: Commercialization

  // pin: the PIN prompt.  B8: anything else put in this window ends the wizard that was in it (its progress is
  // saved); the PIN prompt only stands in front of it, and the wizard comes back as it was, with what was typed
  // in it, after the login (requireLogin) or when the prompt is closed (dismissStage2Modal).
  let stage2Opener = null;         // where the keyboard was before the window opened: it goes back there when closed
  function openStage2Modal(titleText, contentNode, { pin = false } = {}) {
    const m = $("stage2Modal");
    const active = document.activeElement;
    if (m.hidden && active && active !== document.body && !m.contains(active)) stage2Opener = active;
    loginOpen = false;             // whatever was in it is replaced (openPinModal sets it again)
    if (S.wiz && contentNode !== S.wiz.box) {
      S.wiz.hide();
      if (!pin) S.wiz = null;
    }
    $("stage2ModalTitle").textContent = titleText;
    const body = $("stage2ModalBody");
    body.innerHTML = "";
    body.append(contentNode);
    m.hidden = false;
    if (S.wiz && contentNode === S.wiz.box) S.wiz.show();
  }

  function closeStage2Modal() {
    const m = $("stage2Modal");
    if (m) m.hidden = true;
    loginOpen = false;
    if (S.wiz) S.wiz.hide();       // a login that succeeded brings the wizard back (requireLogin)
  }

  // Tab in this window (B8: the wizard opens by itself now): the keyboard goes round the window's controls and the
  // alarm dock above it ("Acknowledge", "click to enable"), never to the page behind
  function tabInStage2(e, front) {
    const sel = "button, [href], input, select, textarea, summary, [tabindex]:not([tabindex='-1'])";
    const list = [...$("alarmDock").querySelectorAll("button"), ...front.querySelectorAll(sel)]
      .filter((el) => !el.disabled && el.offsetParent !== null);
    if (!list.length) return;
    const i = list.indexOf(document.activeElement);
    if (i === -1 && front.contains(document.activeElement)) return;   // e.g. the step itself: on from there
    e.preventDefault();
    const next = i === -1 ? 0 : (i + (e.shiftKey ? -1 : 1) + list.length) % list.length;
    list[next].focus();
  }

  // The window's ✕, its backdrop, Esc, and the wizard's "Finish": done with what was in it, the wizard too.  A PIN
  // prompt standing in front of the wizard (a 401 in it) closes back to the wizard, as it was, without trying the
  // save that asked for the login again (that would open the prompt again at once).
  function dismissStage2Modal() {
    if (loginOpen && S.wiz && !S.wiz.box.isConnected) {
      resumeWizard(false);
      return;
    }
    const wasWizard = !!S.wiz;
    closeStage2Modal();
    S.wiz = null;
    const back = stage2Opener || (wasWizard ? $("btnWizard") : null);
    stage2Opener = null;
    if (back && back !== document.body && back.isConnected && typeof back.focus === "function") back.focus({ preventScroll: true });
  }

  // B8: the "Say a rule" card is lent to the wizard's rules step, so the wizard uses the same microphone, text and
  // confirmation card (no second copy).  It goes back to the sidebar whenever the wizard leaves the screen: its
  // handlers and the rest of the page find its parts by id, which a wizard out of the page would hide.
  let sayCard = null;
  let sayHome = null;       // the marker left in the sidebar while the card is lent
  function lendSayCard(slot) {
    sayCard = sayCard || document.querySelector(".sidebar .card.say");
    if (!sayCard || !slot) return;
    if (!sayHome) {
      sayHome = document.createComment("the say-a-rule card is in the setup wizard");
      sayCard.replaceWith(sayHome);
    }
    slot.append(sayCard);
  }
  function returnSayCard() {
    if (!sayHome || !sayCard) return;
    sayHome.replaceWith(sayCard);
    sayHome = null;
  }

  // ------------------------------------------------------------------ B5: login, keys, LAN access
  // The PIN prompt doubles as the login: api() opens it on a 401.  Messages come from the error's code
  // (docs/INTERFACES.md section 4), so they follow the page language.
  const AUTH = { digits: [6, 12] };
  let loginOpen = false;

  function authErrorText(e) {
    switch (e && e.code) {
      case "wrong_pin": return t("auth_wrong_pin");
      case "busy": return t("auth_busy");      // other tries still being checked, not a lock
      case "locked": return t("auth_locked", { min: Math.max(1, Math.round((e.retryAfter || 300) / 60)) });
      case "no_pin": return t("auth_no_pin");
      case "local_only": return t("auth_local_only");
      case "bad_pin": return t("auth_bad_pin", { min: AUTH.digits[0], max: AUTH.digits[1] });
      case "settings_off": return t("auth_no_login");
      case "pin_damaged": return t("auth_pin_damaged");
      case "login_required": return t("auth_login_needed");
      case "session_required": return t("auth_login_needed");
      case "state_unwritable": return t("auth_state_unwritable");
      case "settings_busy": case "rebuilding": return t("auth_try_again");
      case "too_large": case "bad_name": return t("auth_bad_request");
      case "key_scope": case "bad_key": return t("auth_key_refused");
      case "unknown_key": return t("auth_unknown_key");
      case "too_many_keys": return t("auth_too_many_keys");
      default: return t("auth_failed", { detail: (e && (e.detail || e.message)) || "" });
    }
  }

  // {auth_required, has_pin, logged_in, local, pin_digits, lan}; {no_login: true} on a config without login
  async function authStatus() {
    try {
      const st = await api("/api/auth/status", { noLogin: true });
      if (st && Array.isArray(st.pin_digits) && st.pin_digits.length === 2) AUTH.digits = st.pin_digits;
      return st || {};
    } catch (e) {
      if (e && e.code === "settings_off") return { no_login: true };
      throw e;
    }
  }

  // Several requests can answer 401 at once (the poll, the loaders): one prompt, opened once
  let loginPending = false;
  function requireLogin() {
    if (loginOpen || loginPending) return;
    loginPending = true;
    openPinModal(resumeWizard, true).finally(() => { loginPending = false; });
  }

  // B8: after a login, the wizard the PIN prompt stood in front of comes back as it was (a 401 in the middle of
  // the wizard, e.g. a session that ended); nothing when there is none, or when it is still on the screen
  // afterLogin false: the prompt was closed without a login (the step that answered 401 is not saved again yet)
  function resumeWizard(afterLogin = true) {
    if (!S.wiz || S.wiz.box.isConnected) return;
    S.wiz.afterLogin = afterLogin;
    openStage2Modal(t("wizard_title"), S.wiz.box);
  }

  // The camera dialogs and the wizard change settings, which needs a session on a config with a login (B5).  Not
  // logged in: the PIN prompt first, then next(); meanwhile a 401's own prompt (requireLogin) does not draw over it,
  // which would drop next().  localToo: also on this PC (the wizard asks for the PIN itself there, at step 1).  A
  // status that cannot be read counts as logged in: the request itself then answers 401 and opens the prompt
  async function needsLogin(localToo) {
    try {
      const st = await authStatus();
      return !st.no_login && !st.logged_in && (localToo || !st.local);
    } catch {
      return false;
    }
  }
  function loginThen(next) {
    loginPending = true;
    openPinModal(next).finally(() => { loginPending = false; });
  }

  function onLoggedIn() {
    // Nothing could load before the login (opened from the LAN): init() is still waiting in
    // loadConfig(), which builds the page once it loads; wake it now rather than at its next try
    if (!S.config) { wakeConfig(); return; }
    S.rulesLoaded = false;
    S.eventsLoaded = false;
    restartStreams();
    schedulePoll(0);
  }

  // fromApi: opened because a request answered 401, not by the PIN button
  async function openPinModal(onSuccess, fromApi = false) {
    let st;
    try {
      st = await authStatus();
    } catch (e) {
      if (!fromApi) toast(t("err_generic", { detail: e.detail || e.message }), true);
      return;
    }
    if (st.no_login) { if (!fromApi) toast(t("auth_no_login")); return; }
    if (st.logged_in) {
      if (onSuccess) onSuccess();
      else if (!fromApi) openAccessPanel(st);
      return;
    }
    const [minD, maxD] = AUTH.digits;
    let inputPin = "";
    const box = h("div", { class: "pin-pad-container", tabindex: "0" });
    const disp = h("div", { class: "pin-display", text: "○".repeat(minD) });
    const msg = h("div", { class: "field-label", role: "status", style: "color:var(--text-2);",
                           text: st.has_pin ? t("pin_enter") : t("auth_no_pin") });
    if (!st.has_pin) msg.style.color = "var(--critical-hi)";
    const grid = h("div", { class: "pin-grid" });

    function updateDisp() {      // dots only: the digits are never shown on screen
      disp.textContent = "●".repeat(inputPin.length).padEnd(Math.max(minD, inputPin.length), "○");
    }

    let sending = false;
    async function submit() {
      if (!st.has_pin || sending || inputPin.length < minD) return;
      sending = true;
      try {
        await api("/api/auth/login", { method: "POST", json: { pin: inputPin }, noLogin: true });
        closeStage2Modal();
        toast(t("auth_logged_in"));
        onLoggedIn();
        if (onSuccess) onSuccess();
      } catch (e) {
        msg.textContent = authErrorText(e);
        msg.style.color = "var(--critical-hi)";
        inputPin = "";
        updateDisp();
      } finally {
        sending = false;
      }
    }

    function press(k) {
      if (k === "C") inputPin = "";
      else if (k === "OK") { submit(); return; }
      else if (inputPin.length < maxD) inputPin += String(k);   // submit with OK, not at the last digit
      updateDisp();
    }
    [1, 2, 3, 4, 5, 6, 7, 8, 9, "C", 0, "OK"].forEach((k) => {
      grid.append(h("button", { type: "button", class: "pin-key", text: String(k), onclick: () => press(k) }));
    });
    box.addEventListener("keydown", (e) => {      // a keyboard works too
      if (/^[0-9]$/.test(e.key)) press(Number(e.key));
      else if (e.key === "Enter") press("OK");
      else if (e.key === "Backspace") { inputPin = inputPin.slice(0, -1); updateDisp(); }
      else return;
      e.preventDefault();
    });

    box.append(msg, disp, grid);
    openStage2Modal(t("btn_pin"), box, { pin: true });
    loginOpen = true;
    box.focus();
  }

  // Logged in: log out, LAN access, API keys, change the PIN
  function openAccessPanel(st) {
    const [minD, maxD] = AUTH.digits;
    const msg = h("div", { class: "field-label", role: "status", style: "min-height:1.2em;" });
    const say = (text, bad = false) => {
      msg.textContent = text;
      msg.style.color = bad ? "var(--critical-hi)" : "var(--text-2)";
    };
    const section = (title, ...kids) => h("div", { class: "diag-section" },
      h("div", { class: "diag-sec-title", text: title }), ...kids);
    const row = (...kids) => h("div", { style: "display:flex; gap:8px; flex-wrap:wrap; align-items:center;" }, ...kids);

    const btnOut = h("button", { type: "button", class: "btn btn-secondary", text: t("access_logout"), onclick: async () => {
      try {
        await api("/api/auth/logout", { method: "POST", noLogin: true });
        closeStage2Modal();
        toast(t("auth_logged_out"));
      } catch (e) {
        // Only state_unwritable clears this browser's cookie (the session itself could not be
        // ended); any other answer (rebuilding, settings_busy, no answer) leaves it logged in
        if (e && e.code === "state_unwritable") {
          closeStage2Modal();
          toast(t("auth_logout_partly"), true);
        } else {
          say(authErrorText(e), true);        // still logged in: say so, keep the panel open
        }
      }
    } });

    let lan = (st && st.lan) || { enabled: false, active: false };
    const lanText = h("div", { class: "diag-item-text" });
    const btnLan = h("button", { type: "button", class: "btn btn-secondary" });
    const drawLan = () => {
      const wish = lan.enabled !== lan.active ? ` ${t(lan.enabled ? "access_lan_wish_on" : "access_lan_wish_off")}` : "";
      lanText.textContent = t(lan.active ? "access_lan_on" : "access_lan_off") + wish;
      btnLan.textContent = t(lan.enabled ? "access_lan_disable" : "access_lan_enable");
    };
    btnLan.addEventListener("click", async () => {
      btnLan.disabled = true;
      try {
        const r = await api("/api/auth/lan", { method: "POST", json: { enabled: !lan.enabled } });
        lan = { ...lan, enabled: !!r.enabled };
        drawLan();
        say(t(r.restarting ? "access_lan_restarting" : r.restart_required ? "access_lan_restart" : "access_lan_same"));
      } catch (e) {
        say(authErrorText(e), true);
      } finally {
        btnLan.disabled = false;
      }
    });
    drawLan();

    const keyList = h("ul", { class: "diag-action-list" });
    const shown = h("div", { hidden: true, style: "display:flex; flex-direction:column; gap:6px;" });
    async function loadKeys() {
      try {
        const keys = await api("/api/auth/keys");
        keyList.replaceChildren(...(Array.isArray(keys) && keys.length ? keys.map((k) => h("li", {},
          h("span", { text: `${k.name} · ${t(k.scope === "write" ? "access_key_scope_write" : "access_key_scope_read")}`
                            + (isNum(k.created) ? ` · ${new Date(k.created * 1000).toLocaleDateString()}` : "") }),
          " ",
          h("button", { type: "button", class: "btn btn-secondary", text: t("access_key_revoke"), onclick: async () => {
            try {
              await api(`/api/auth/keys/${encodeURIComponent(k.id)}`, { method: "DELETE" });
              say(t("access_key_revoked"));
              shown.hidden = true;
            } catch (e) {
              say(authErrorText(e), true);
            }
            loadKeys();
          } }))) : [h("li", { text: t("access_keys_none") })]));
      } catch (e) {
        say(authErrorText(e), true);
      }
    }
    const inpName = h("input", { class: "field-input", maxlength: "64", autocomplete: "off",
                                 placeholder: t("access_key_name"), "aria-label": t("access_key_name") });
    const selScope = h("select", { class: "field-select", "aria-label": t("access_key_scope") },
      h("option", { value: "read", text: t("access_key_scope_read") }),
      h("option", { value: "write", text: t("access_key_scope_write") }));
    const btnCreate = h("button", { type: "button", class: "btn btn-primary", text: t("access_key_create") });
    btnCreate.addEventListener("click", async () => {
      if (!inpName.value.trim()) { inpName.focus(); return; }
      btnCreate.disabled = true;
      try {
        const k = await api("/api/auth/keys", { method: "POST", json: { name: inpName.value.trim(), scope: selScope.value } });
        const out = h("input", { class: "field-input", readonly: true, value: k.key, spellcheck: "false" });
        const copy = h("button", { type: "button", class: "btn btn-secondary", text: t("access_key_copy"), onclick: () => {
          out.select();
          if (navigator.clipboard) navigator.clipboard.writeText(k.key).catch(() => document.execCommand("copy"));
          else document.execCommand("copy");
        } });
        shown.replaceChildren(h("div", { class: "field-label", text: t("access_key_once") }), row(out, copy));
        shown.hidden = false;
        inpName.value = "";
        say("");
        loadKeys();
      } catch (e) {
        say(authErrorText(e), true);
      } finally {
        btnCreate.disabled = false;
      }
    });

    const pinField = (label) => h("input", { type: "password", class: "field-input", inputmode: "numeric",
                                              autocomplete: "off", maxlength: String(maxD), "aria-label": label,
                                              placeholder: label });
    const inOld = pinField(t("access_old_pin"));
    const inNew = pinField(t("access_new_pin"));
    const inNew2 = pinField(t("access_new_pin2"));
    const btnPin = h("button", { type: "button", class: "btn btn-secondary", text: t("access_change_pin") });
    btnPin.addEventListener("click", async () => {
      const re = new RegExp(`^[0-9]{${minD},${maxD}}$`);
      if (!re.test(inNew.value.trim())) { say(t("auth_bad_pin", { min: minD, max: maxD }), true); return; }
      if (inNew.value.trim() !== inNew2.value.trim()) { say(t("access_pin_mismatch"), true); return; }
      btnPin.disabled = true;
      try {
        await api("/api/auth/setup", { method: "POST", json: { pin: inNew.value.trim(), old_pin: inOld.value.trim() } });
        inOld.value = inNew.value = inNew2.value = "";
        say(t("access_pin_changed"));
      } catch (e) {
        say(authErrorText(e), true);
      } finally {
        btnPin.disabled = false;
      }
    });

    const wrap = h("div", { class: "diag-card" },
      section(t("access_logged_in"), row(btnOut)),
      section(t("access_lan"), lanText, row(btnLan)),
      section(t("access_keys"), keyList, row(inpName, selScope, btnCreate), shown),
      section(t("access_change_pin"), row(inOld, inNew, inNew2, btnPin)),
      msg);
    openStage2Modal(t("access_title"), wrap);
    loadKeys();
  }

  async function openStatusDiag() {
    try {
      // the words come from the server in the dashboard's language (sayguard/status.py); web/status.js draws them.
      // A 401 (from the LAN, not logged in) opens the PIN prompt
      const d = await api(`/api/status/plain?lang=${lang}`);
      const card = window.SayGuardStatus.render(d, lang, h);
      card.dataset.statusWindow = "";          // B10: Esc closes this window (bindUi)
      openStage2Modal(t("diag_title"), card);
      if (window.SayGuardStatus) window.SayGuardStatus.refresh();      // the header light shows the same answer
    } catch (err) {
      if (!(err && err.status === 401)) toast(t("status_load_failed"), true);   // 401: the PIN prompt is open
    }
  }

  // ------------------------------------------------------------------ B8: the setup wizard
  // PIN (B5) -> cameras (B6's form) -> safety mode -> rules (the "Say a rule" card itself) -> alarm (B3's sound).
  // The progress and the chosen mode are saved in local.yaml through /api/setup (sayguard/wizard.py), so the wizard
  // opens again where it was left; whether it opens by itself is the server's answer (wants_wizard, unit-tested).
  const WIZ_STEPS = ["pin", "cameras", "mode", "rules", "alarm"];
  const ALARM_TEST_BEEPS = 3;          // "Test alarm": three of the alarm's own beeps
  const ALARM_TEST_GAP_MS = 600;

  // On the first start (no PIN or no camera yet) the wizard opens by itself.  Never on a config without local_file
  // (docs/INTERFACES.md section 2); the server answers open: false there too.  A wizard left half-way after that
  // does not cover the dashboard at every load: the ⚡ button is marked and opens it where it was.
  const SETUP_TRIES = 3;               // GET /api/setup at the page load, SETUP_RETRY_MS apart (503 busy, no answer)
  const SETUP_RETRY_MS = 2000;
  async function openWizardIfFirstRun() {
    if (S.config && S.config.saves_settings === false) return;
    let st = null;
    for (let i = 0; i < SETUP_TRIES && !st; i++) {
      if (i) await sleep(SETUP_RETRY_MS);
      try {
        st = await api("/api/setup", { noLogin: true });
      } catch (e) {
        if (e && e.status === 401) return;     // from the LAN before a login: its PIN prompt comes first
      }
    }
    if (!st || typeof st !== "object") return;  // still not readable: the ⚡ button opens it
    markWizardButton(st.saves_settings === true && st.done !== true && st.step !== "pin");
    if (st.open === true && !S.wiz && $("stage2Modal").hidden && modal.hidden) openWizard({ auto: true });
  }

  // the ⚡ button while a wizard left half-way is not finished
  function markWizardButton(unfinished) {
    const btn = $("btnWizard");
    if (!btn) return;
    btn.classList.toggle("has-todo", !!unfinished);
    if (unfinished) btn.title = t("wiz_unfinished");
    else btn.removeAttribute("title");
  }

  // a failed /api/setup write as the owner reads it: the code's text, else what api() said (no network, timeout)
  const wizErr = (e) => (e && e.code ? authErrorText(e) : (e && (e.detail || e.message)) || t("err_server"));

  // "Test alarm": the alarm's own beep (web/alarm.js createBeeper), ALARM_TEST_BEEPS times, from the click that lets
  // the page sound.  Off (muted) or not allowed by the browser: says so instead.  say(text, bad) -> beeps played
  async function testAlarm(say) {
    if (!alarm) { say(t("alarm_failed"), true); return 0; }
    const ok = await unlockAudio();
    renderAlarmUi();
    if (!ok) { say(t(audioSupported() ? "alarm_unlock_failed" : "alarm_unsupported"), true); return 0; }
    if (alarm.muted) { say(t("wiz_alarm_test_muted"), true); return 0; }
    let played = 0;
    for (let i = 0; i < ALARM_TEST_BEEPS; i++) {
      if (i) await sleep(ALARM_TEST_GAP_MS);
      if (alarmBeep()) played += 1;
    }
    say(played ? t("wiz_alarm_test_done", { n: played }) : t("alarm_unlock_failed"), !played);
    return played;
  }

  // auto: opened by itself at the page load (openWizardIfFirstRun), not by the ⚡ button (whose click passes an event)
  async function openWizard(opts) {
    const auto = !!(opts && opts.auto === true);
    // from the LAN before logging in, every read answers 401 and opens the PIN prompt in this same window, which
    // replaces the wizard (and step 2's brand list and zones cannot be read): log in first, then open the wizard
    // (openPinModal wakes the config load, then calls this again).  On this PC, step 1 asks for the PIN itself
    if (await needsLogin(false)) { loginThen(openWizard); return; }
    let addedHere = 0;          // cameras added in this run of the wizard (step 2), for the last step
    let templatesAskedAgain = false;
    await loadTemplates();
    let hasPin = true;          // unknown counts as set: then the current PIN is asked for
    let loggedIn = false;
    let noLogin = false;        // a config without local_file: no PIN at all (docs/INTERFACES.md section 2)
    try {
      const st = await authStatus();
      noLogin = !!st.no_login;
      hasPin = !noLogin && st.has_pin !== false;
      loggedIn = !!st.logged_in;
    } catch {}
    // where it was left (GET /api/setup); a config without local_file saves nothing, so it starts at the PIN
    let saved = {};
    let savedRead = false;      // unreadable (503, no answer): from the start; Next and Back (go) then save no step
                                // (the mode's and Finish's own saves still write theirs)
    try {
      saved = (await api("/api/setup", { noLogin: true })) || {};
      savedRead = true;
    } catch { /* unreadable: from the start */ }
    const saves = !noLogin && saved.saves_settings !== false;
    const wasDone = saved.done === true;    // finished before: walking it again does not mark the ⚡ button
    let mode = saved.mode === "helmet" || saved.mode === "warehouse" ? saved.mode : null;
    // finished: from the start again (the ⚡ button), not at its last step
    const resumeAt = !saved.done && WIZ_STEPS.includes(saved.step) ? saved.step : "pin";
    // the PIN step first while this browser is not logged in (it logs in there), then on from where it was left
    let currentStep = noLogin || (hasPin && loggedIn) ? resumeAt : "pin";
    let rulesBefore = null;     // the rules there were when the rules step first showed (after they loaded)
    let pinNote = "";           // said on the PIN step once it is drawn again (a PIN set in another window)

    const box = h("div", { class: "wizard-box" });
    // the page's language buttons are behind the window: the same two here (setLang draws the wizard again)
    const langs = h("div", { class: "seg wiz-lang", role: "group", "aria-label": t("lang_group") },
      [["en", "EN"], ["zh", "中文"]].map(([code, label]) => h("button", {
        type: "button", class: "seg-btn", dataset: { lang: code }, "aria-pressed": String(lang === code), text: label,
        onclick: () => setLang(code) })));
    const pills = WIZ_STEPS.map(() => h("div", { class: "wizard-step-pill" }));
    const indicator = h("div", { class: "wizard-steps-indicator" }, pills);
    const stepArea = h("div", { class: "wizard-content", tabindex: "-1" });
    let saySlot = null;         // where the "Say a rule" card goes while the rules step is on the screen
    let stepUnsaved = false;    // the last step's save answered 401: saved again after the login (show())
    let modePick = null;        // the mode card picked and not saved yet (kept across a language switch)
    const wiz = {
      box,
      afterLogin: true,
      show() {
        if (currentStep === "rules" && saySlot) lendSayCard(saySlot);
        // the step whose save answered 401, again after the login; not when the prompt was only closed
        if (stepUnsaved && this.afterLogin && currentStep !== "pin") saveStep(currentStep);
        this.afterLogin = true;
        focusStep();
      },
      hide() { returnSayCard(); },
      focus() { focusStep(); },
      // another language: the window's title, the pills and this step drawn again, with what was typed in its
      // fields (a camera's test is to be done again: its result was drawn in the other language)
      relang() {
        $("stage2ModalTitle").textContent = t("wizard_title");
        langs.setAttribute("aria-label", t("lang_group"));
        const fields = () => [...stepArea.querySelectorAll("input, select")].filter((el) => !el.closest(".card.say"));
        const typed = fields().map((el) => [el.tagName, el.type, el.value]);
        renderStep();
        const now = fields();
        if (now.length !== typed.length) return;
        // the selects first (a brand changes which fields show), then the fields, as if typed again
        for (const pass of ["SELECT", "INPUT"]) {
          now.forEach((el, i) => {
            const [tag, type, value] = typed[i];
            if (tag !== pass || el.tagName !== tag || el.type !== type || el.value === value) return;
            el.value = value;
            el.dispatchEvent(new Event(tag === "SELECT" ? "change" : "input", { bubbles: true }));
          });
        }
      },
    };

    // The progress when the wizard moves to another step.  A failure is said and the wizard goes on (the next step
    // saves again); a 401 says nothing here: its PIN prompt opens, the wizard comes back after the login and saves
    // the step then.
    function saveStep(step) {
      stepUnsaved = false;
      api("/api/setup", { method: "PUT", json: { step } }).catch((e) => {
        if (e && e.status === 401) stepUnsaved = true;
        else toast(t("wiz_save_failed", { detail: wizErr(e) }), true);
      });
    }

    // the keyboard goes into the step: its first field, the chosen card or the switch; else the step itself
    function focusStep() {
      if (!box.isConnected) return;
      const el = stepArea.querySelector("input, select, .wiz-mode[aria-pressed='true'], .switch") || stepArea;
      el.focus({ preventScroll: true });
    }

    // to another step; it is saved, so the wizard opens there again (not the PIN step: the wizard starts there
    // anyway, and nothing may be written before the login)
    let movedOn = currentStep !== "pin";    // past the PIN step once: from then on its "Next" goes to the cameras
    const go = (step) => {
      if (S.wiz !== wiz) return;          // closed meanwhile (a login or a save that answered late): writes nothing
      if (step !== "pin") movedOn = true;
      currentStep = step;
      if (saves && savedRead && step !== "pin") {
        saveStep(step);
        if (!wasDone) markWizardButton(true);
      }
      renderStep();
      focusStep();
    };
    const back = (step) => h("button", { type: "button", class: "btn btn-ghost", text: t("wiz_back"), onclick: () => go(step) });
    const actions = (...kids) => h("div", { class: "wizard-actions" }, kids);
    const errLine = () => h("div", { class: "field-label", role: "alert", style: "color:var(--critical-hi); min-height:1em;" });

    function renderStep() {
      // only the wizard on the screen draws: a closed or dropped one (a late answer, a click) must not take the
      // "Say a rule" card back from another one, nor clear its hooks
      if (S.wiz !== wiz) return;
      const at = WIZ_STEPS.indexOf(currentStep);
      pills.forEach((p, i) => {
        p.className = `wizard-step-pill ${i === at ? "current" : i < at ? "done" : ""}`;
        p.textContent = t(`wizard_step${i + 1}`);
        if (i === at) p.setAttribute("aria-current", "step");
        else p.removeAttribute("aria-current");
      });
      if (currentStep !== "rules") {
        saySlot = null;
        returnSayCard();
      }
      S.wizCams = S.wizRules = S.wizAlarm = null;
      stepArea.replaceChildren();

      if (currentStep === "pin") {
        // Step 1: PIN (B5).  No PIN yet: set one, which logs this browser in.  A PIN already set: log in
        // with it (not needed when this device is logged in already), and optionally set a new one.
        const [minD, maxD] = AUTH.digits;
        const digits = { min: minD, max: maxD };
        const pinField = (key) => h("input", { type: "password", class: "field-input", inputmode: "numeric",
                                                autocomplete: "off", maxlength: String(maxD), id: `wizpin-${key}` });
        const labelled = (key, input, vars) => [h("label", { class: "field-label", for: input.id, text: t(key, vars) }), input];
        const oldKey = loggedIn ? "wiz_pin_current_opt" : "wiz_pin_current";
        const inpOld = hasPin ? pinField(oldKey) : null;
        const inpNew = pinField(hasPin ? "wiz_pin_new_opt" : "wiz_pin_set");
        const inpConfirm = pinField(hasPin ? "wiz_pin_new_again" : "wiz_pin_set_again");
        const enterIsNext = (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); btnNext.click(); } };
        for (const el of [inpOld, inpNew, inpConfirm]) if (el) el.addEventListener("keydown", enterIsNext);
        const pinMsg = h("div", { class: "field-label", role: "status", style: "color:var(--critical-hi); min-height:1em;",
                                  text: pinNote });
        pinNote = "";
        const fields = h("div", { style: "display:flex; flex-direction:column; gap:12px;" });
        if (noLogin) {
          fields.append(h("p", { style: "color:var(--text-2);", text: t("auth_no_login") }));
        } else if (hasPin) {
          fields.append(...labelled(oldKey, inpOld), ...labelled("wiz_pin_new_opt", inpNew, digits),
                        ...labelled("wiz_pin_new_again", inpConfirm));
        } else {
          fields.append(...labelled("wiz_pin_set", inpNew, digits), ...labelled("wiz_pin_set_again", inpConfirm));
        }
        // the step it was left at, when it opened again at the PIN to log in; "Back" to here goes on to the cameras
        const next = !movedOn && resumeAt !== "pin" ? resumeAt : "cameras";
        const btnNext = h("button", { type: "button", class: "btn btn-primary",
                                      text: t(next === "cameras" ? "wiz_pin_next" : "wiz_next"), onclick: async () => {
          const oldPin = inpOld ? inpOld.value.trim() : "";
          const newPin = inpNew.value.trim();
          const confirmPin = inpConfirm.value.trim();
          pinMsg.textContent = "";
          if (noLogin) { go(next); return; }
          if (hasPin && !oldPin && (!loggedIn || newPin)) { pinMsg.textContent = t("wiz_pin_need_current"); return; }
          if (newPin || !hasPin) {
            if (!new RegExp(`^[0-9]{${minD},${maxD}}$`).test(newPin)) { pinMsg.textContent = t("auth_bad_pin", digits); return; }
            if (newPin !== confirmPin) { pinMsg.textContent = t("wiz_pin_mismatch"); return; }
          }
          btnNext.disabled = true;
          // the first PIN set meanwhile in another window (two tabs opened the wizard by themselves): this one
          // asks for it, rather than sending a setup without the current PIN, which counts as a wrong PIN
          const setElsewhere = async () => {
            try {
              const st = await authStatus();
              if (st.no_login || !st.has_pin) return false;
              hasPin = true;
              loggedIn = !!st.logged_in;
              return true;
            } catch {
              return false;
            }
          };
          if (!hasPin && await setElsewhere()) {
            btnNext.disabled = false;
            pinNote = t(loggedIn ? "wiz_pin_set_elsewhere_in" : "wiz_pin_set_elsewhere");
            renderStep();
            focusStep();
            return;
          }
          try {
            if (!hasPin) {
              await api("/api/auth/setup", { method: "POST", json: { pin: newPin }, noLogin: true });
              hasPin = loggedIn = true;
            } else {
              if (!loggedIn) {
                await api("/api/auth/login", { method: "POST", json: { pin: oldPin }, noLogin: true });
                loggedIn = true;
              }
              if (newPin) await api("/api/auth/setup", { method: "POST", json: { pin: newPin, old_pin: oldPin }, noLogin: true });
            }
            go(next);
          } catch (err) {
            pinMsg.textContent = authErrorText(err);
            // the first PIN may be saved even though logging in failed (503): ask again, so the form asks for
            // the current PIN from now on instead of offering first-time setup that would only answer 401
            if (!hasPin && await setElsewhere()) {
              pinNote = pinMsg.textContent;      // drawn again: the message stays
              renderStep();
              focusStep();
              return;
            }
          } finally {
            btnNext.disabled = false;
          }
        }});
        stepArea.append(h("div", { style: "display:flex; flex-direction:column; gap:12px;" },
          noLogin ? null : h("p", { style: "color:var(--text-2);", text: t(hasPin ? "wiz_pin_intro_set" : "wiz_pin_intro_new") }),
          fields,
          pinMsg,
          actions(btnNext)));
      } else if (currentStep === "cameras") {
        // what the form needs may be missing: the brand list failed when the wizard opened (the network, or a
        // session that ended in between), or the config (the zones) is still on its way after a login from the
        // LAN.  Say so, ask for the list once more, and wait for the config (while step 2 is open), then draw
        const needList = !camTemplates && !templatesAskedAgain;
        if (needList || !S.config) {
          stepArea.append(h("p", { class: "field-label", role: "status", text: t("cam_loading") }));
          const again = () => { if (currentStep === "cameras" && stepArea.isConnected) renderStep(); };
          if (needList) {
            templatesAskedAgain = true;
            loadTemplates().then(again);
          } else {
            setTimeout(again, 300);
          }
          return;
        }
        // Step 2: the same form as "Add camera"; each camera added is saved and applied at once, and the
        // form clears for the next one.  Where cameras cannot be saved (no local_file, warehouse mode) the intro
        // says why instead of "saved at once"; the form still tests a camera.
        const count = h("div", { class: "field-label", role: "status", "aria-live": "polite",
          text: addedHere ? t("wiz_cam_added_n", { n: addedHere }) : "" });
        const form = cameraForm({
          keepOpen: true,
          onAdded: () => {
            addedHere += 1;
            count.textContent = t("wiz_cam_added_n", { n: addedHere });
          },
        });
        stepArea.append(h("div", { style: "display:flex; flex-direction:column; gap:12px;" },
          h("p", { style: "color:var(--text-2);", text: camSaveBlock() || t("wiz_cam_intro") }),
          form.node,
          actions(back("pin"), count,
            h("button", { type: "button", class: "btn btn-primary", text: t("wiz_next"), onclick: () => go("mode") }))));
      } else if (currentStep === "mode") {
        // Step 3: the safety mode, saved in local.yaml (setup.mode).  It is recorded only: warehouse mode needs a
        // floor plan the installer calibrates in the config file, so the note says what each choice means here.
        const running = S.site ? "warehouse" : "helmet";
        let pick = modePick || mode || running;
        const note = h("p", { class: "wiz-note", role: "status", "aria-live": "polite" });
        const msg = errLine();
        const cards = ["helmet", "warehouse"].map((id) => h("button", {
          type: "button", class: "card wiz-mode", dataset: { mode: id }, onclick: () => { pick = modePick = id; draw(); } },
          h("span", { class: "wiz-mode-title", text: t(`wiz_mode_${id}`) }),
          h("span", { class: "wiz-mode-desc", text: t(`wiz_mode_${id}_desc`) })));
        const draw = () => {
          cards.forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.mode === pick)));
          note.textContent = [t(`wiz_mode_${pick}_${pick === running ? "here" : "other"}`),
            !saves ? t("wiz_mode_not_saved") : pick !== running ? t("wiz_mode_saved_note") : ""].filter(Boolean).join(" ");
        };
        draw();
        const btnNext = h("button", { type: "button", class: "btn btn-primary", text: t("wiz_next") });
        btnNext.addEventListener("click", async () => {
          msg.textContent = "";
          if (saves) {
            btnNext.disabled = true;
            try {
              await api("/api/setup", { method: "PUT", json: { mode: pick, step: "rules" } });
            } catch (e) {
              if (!(e && e.status === 401)) msg.textContent = t("wiz_save_failed", { detail: wizErr(e) });
              btnNext.disabled = false;
              return;
            }
          }
          mode = pick;
          modePick = null;
          // the owner went elsewhere while it saved (Back): the mode is saved, the screen stays where it is
          if (S.wiz !== wiz || currentStep !== "mode") return;
          currentStep = "rules";       // saved with the mode
          renderStep();
          focusStep();
        });
        stepArea.append(h("div", { style: "display:flex; flex-direction:column; gap:14px;" },
          h("p", { style: "color:var(--text-2);", text: t("wiz_mode_intro") }),
          h("div", { class: "wiz-modes" }, cards),
          note,
          msg,
          actions(back("cameras"), btnNext)));
      } else if (currentStep === "rules") {
        // Step 4: a rule said or typed, through the dashboard's own card (microphone, text, confirmation card,
        // "Activate rule"), lent to the wizard while this step is on the screen.  Skipping keeps the default rules.
        const nowLine = h("p", { class: "field-label", role: "status", "aria-live": "polite" });
        S.wizRules = () => {
          if (S.wiz !== wiz) { S.wizRules = null; return; }
          if (!rulesBefore && S.rulesLoaded) rulesBefore = new Set(S.rules.map((r) => r.id));
          const on = S.rules.filter((r) => r.enabled !== false).length;
          const added = rulesBefore ? S.rules.filter((r) => !rulesBefore.has(r.id)).length : 0;
          nowLine.textContent = [on ? t("wiz_rules_now", { n: on }) : t("wiz_rules_none"),
            added ? t("wiz_rules_added_n", { n: added }) : ""].filter(Boolean).join(" · ");
        };
        S.wizRules();
        saySlot = h("div", { class: "wiz-say" });
        // the card goes back to the sidebar, behind the wizard, when the step changes: not while its rule is
        // being recorded or checked, or waits on its card (it would never be activated)
        const waitMsg = errLine();
        const leave = (step) => {
          if (S.busy || S.proposal || R.phase !== "idle") { waitMsg.textContent = t("wiz_rules_pending"); return; }
          go(step);
        };
        stepArea.append(h("div", { style: "display:flex; flex-direction:column; gap:12px;" },
          h("p", { style: "color:var(--text-2);", text: t("wiz_rules_intro") }),
          saySlot,
          nowLine,
          waitMsg,
          actions(h("button", { type: "button", class: "btn btn-ghost", text: t("wiz_back"), onclick: () => leave("mode") }),
            h("button", { type: "button", class: "btn btn-ghost", text: t("wiz_rules_skip"), onclick: () => leave("alarm") }),
            h("button", { type: "button", class: "btn btn-primary", text: t("wiz_next"), onclick: () => leave("alarm") }))));
        if (box.isConnected) lendSayCard(saySlot);      // else wiz.show() lends it once the box is on the screen
      } else if (currentStep === "alarm") {
        // Step 5: the alarm sound (B3: its mute, which each browser keeps, and a test with its own beep), and what
        // this wizard has set.  C6's webhook settings get a link here once C6 (#41) is merged.
        // the dashboard's total may still be the one before the last camera was added: applyConfig, which the
        // new config_id brings, redraws this line too
        const camsLine = h("p", { class: "wiz-sum" });
        S.wizCams = () => {
          if (S.wiz !== wiz) { S.wizCams = null; return; }
          camsLine.textContent = t("wiz_s4_cams", { n: addedHere, total: S.cams.length });
        };
        S.wizCams();
        // the rules may still be loading when this step opens first (the wizard opened again here): drawn again
        // with the rule list (renderRules)
        const rulesLine = h("p", { class: "wiz-sum" });
        S.wizRules = () => {
          if (S.wiz !== wiz) { S.wizRules = null; return; }
          rulesLine.textContent = t("wiz_s4_rules", { n: S.rules.filter((r) => r.enabled !== false).length });
        };
        S.wizRules();
        // a mode chosen that this SayGuard does not run (warehouse without the installer's floor plan) says so
        const running = S.site ? "warehouse" : "helmet";
        const modeText = !mode ? t("wiz_s4_mode_none")
          : mode === running ? t("wiz_s4_mode", { mode: t(`wiz_mode_name_${mode}`) })
          : t("wiz_s4_mode_pending", { mode: t(`wiz_mode_name_${mode}`), running: t(`wiz_mode_name_${running}`) });
        const summary = h("div", { class: "diag-section" },
          // a config without local_file has no PIN at all (step 1 said so): no "PIN set" there
          noLogin
            ? h("div", { style: "font-weight:600; color:var(--text-2);", text: t("auth_no_login") })
            : h("div", { style: "font-weight:600; color:var(--good-hi);", text: t("wiz_s4_pin") }),
          camsLine,
          h("p", { class: "wiz-sum", text: modeText }),
          rulesLine);

        const sw = h("button", { type: "button", class: "switch", role: "switch", "aria-label": t("wiz_alarm_switch") });
        const swText = h("span", { class: "wiz-switch-text" });
        S.wizAlarm = () => {
          if (S.wiz !== wiz) { S.wizAlarm = null; return; }
          const on = !!alarm && !alarm.muted;
          sw.setAttribute("aria-checked", String(on));
          sw.disabled = !alarm;
          swText.textContent = t("wiz_alarm_state", { state: t(on ? "wiz_alarm_on" : "wiz_alarm_off") });
        };
        S.wizAlarm();
        const testMsg = h("div", { class: "field-label", role: "status", "aria-live": "polite", style: "min-height:1.2em;" });
        sw.addEventListener("click", () => {
          if (!alarm) return;
          alarm.setMuted(!alarm.muted);         // B3's mute, the same as the 🔔 button: redraws this switch too
          testMsg.textContent = "";             // a test's answer was about the switch as it was
          toast(t(alarm.muted ? "sound_off" : "sound_on"));
        });
        const btnTest = h("button", { type: "button", class: "btn btn-secondary", text: `🔔 ${t("wiz_alarm_test")}` });
        btnTest.addEventListener("click", async () => {
          btnTest.disabled = true;
          try {
            await testAlarm((text, bad) => {
              testMsg.textContent = text;
              testMsg.style.color = bad ? "var(--critical-hi)" : "var(--text-2)";
            });
          } finally {
            btnTest.disabled = false;
          }
        });
        const msg = errLine();
        const btnFinish = h("button", { type: "button", class: "btn btn-primary", text: t("wiz_finish") });
        btnFinish.addEventListener("click", async () => {
          msg.textContent = "";
          if (saves) {
            // done: the dashboard no longer opens the wizard by itself (acceptance 3)
            btnFinish.disabled = true;
            try {
              await api("/api/setup", { method: "PUT", json: { step: "alarm", done: true } });
            } catch (e) {
              if (!(e && e.status === 401)) msg.textContent = t("wiz_save_failed", { detail: wizErr(e) });
              btnFinish.disabled = false;
              return;
            }
            markWizardButton(false);
          }
          // closed meanwhile and something else opened in this window: that one stays
          if (S.wiz === wiz && currentStep === "alarm") dismissStage2Modal();
          toast(t(saves ? "wiz_done" : "wiz_done_unsaved"));
        });
        stepArea.append(h("div", { style: "display:flex; flex-direction:column; gap:14px;" },
          summary,
          h("div", { class: "diag-section" },
            h("p", { style: "color:var(--text-2);", text: t("wiz_alarm_intro") }),
            h("div", { class: "wiz-alarm-row" }, sw, swText, btnTest),
            testMsg,
            h("p", { style: "font-size:12px; color:var(--text-3);", text: t("wiz_alarm_where") })),
          msg,
          actions(back("rules"), btnFinish)));
      }
    }

    box.append(h("div", { class: "wizard-head" }, indicator, langs), stepArea);
    // Not over another window opened while this one was loading: a PIN prompt (a read that needed a login), another
    // wizard (the ⚡ button while the page opened one by itself), or, when it opened by itself, any dialog the owner
    // opened meanwhile.  It is dropped then, before it touches anything shared (S.wiz, the hooks, the "Say a rule"
    // card): the ⚡ button opens it, and a first start opens it again at the next page load.
    if (loginOpen || (S.wiz && S.wiz.box.isConnected) || (auto && (!$("stage2Modal").hidden || !modal.hidden))) return;
    S.wiz = wiz;
    renderStep();
    openStage2Modal(t("wizard_title"), box);
  }

  function bindUi() {
    document.querySelectorAll(".seg-btn").forEach((b) => b.addEventListener("click", () => setLang(b.dataset.lang)));
    $("ruleForm").addEventListener("submit", (e) => {
      e.preventDefault();
      submitText($("ruleText").value);
    });
    $("ruleText").addEventListener("input", () => { S.heardNote = ""; });
    $("examples").addEventListener("click", (e) => {        // delegated: the chips can come from the config
      const chip = e.target instanceof Element ? e.target.closest(".chip") : null;
      if (!chip || chip.disabled) return;
      $("ruleText").value = chip.textContent.trim();
      S.heardNote = "";
      submitText(chip.textContent);
    });
    $("reportBtn").addEventListener("click", openReport);
    modal.addEventListener("click", (e) => {
      if (e.target instanceof Element && e.target.closest("[data-close]")) closeModal();
    });
    document.addEventListener("keydown", (e) => {
      if (modal.hidden) return;
      // a window of its own in front (the PIN prompt a 401 opens over a camera dialog): Esc and Tab are its, not
      // the dialog's behind it, which would close with what was typed in it
      const front = $("stage2Modal");
      if (front && !front.hidden) return;
      if (e.key === "Escape") { e.preventDefault(); closeModal(); }
      else if (e.key === "Tab") trapFocus(e);
    });
    // Esc closes the wizard and the PIN prompt, as the dialog above does (not the PIN & access panel: a new API key
    // is shown there once); added after it, so a dialog behind this window stays open (B8: the wizard opens by
    // itself now)
    document.addEventListener("keydown", (e) => {
      const front = $("stage2Modal");
      if (!front || front.hidden) return;
      // B10 (#37, the lead's note from PR #5): the status window (C4) too; it only shows a reading
      // (marked by openStatusDiag: the PIN & access panel is a .diag-card too, and stays open on Esc)
      const statusShown = !!$("stage2ModalBody").querySelector(":scope > [data-status-window]");
      if (e.key === "Escape" && !e.isComposing && (S.wiz || loginOpen || statusShown)) { e.preventDefault(); dismissStage2Modal(); }
      else if (e.key === "Tab") tabInStage2(e, front);
    });
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && !pollInFlight) schedulePoll(0);
    });
    window.addEventListener("pagehide", () => {
      releaseMic();
      for (const T of tiles.values()) if (T.objUrl) URL.revokeObjectURL(T.objUrl);
    });
    bindMic();

    // B6: above the camera wall
    $("btnAddCam").addEventListener("click", openAddCamera);
    $("btnLocalCopy").addEventListener("click", useLocalCopies);
    $("btnManageCams").addEventListener("click", openManageCameras);

    // Stage II Buttons
    const btnW = $("btnWizard");
    if (btnW) btnW.addEventListener("click", openWizard);

    const btnS = $("btnStatus");
    if (btnS) btnS.addEventListener("click", openStatusDiag);

    const btnP = $("btnPin");
    if (btnP) btnP.addEventListener("click", () => openPinModal());

    bindAlarm();
    // B8: "Acknowledge" and "Click to enable" with the wizard (or the PIN prompt) in front: bindAlarm's handlers, which
    // run first, hand the keyboard to the 🔔 button behind the window or leave it nowhere (the prompt hides); it
    // comes back to the wizard's step, or to the window's first control
    for (const dockBtn of [$("alarmAck"), $("alarmUnlock")]) {
      if (!dockBtn) continue;
      dockBtn.addEventListener("click", () => {
        const front = $("stage2Modal");
        if (!front || front.hidden || front.contains(document.activeElement)) return;
        if (S.wiz && S.wiz.box.isConnected) { S.wiz.focus(); return; }      // the step's field, not the ✕
        const first = [...$("stage2ModalBody").querySelectorAll("button, input, select, textarea, [tabindex]:not([tabindex='-1'])")]
          .find((el) => !el.disabled && el.offsetParent !== null);
        if (first) first.focus({ preventScroll: true });
      });
    }

    const mClose = $("stage2ModalClose");
    if (mClose) mClose.addEventListener("click", dismissStage2Modal);
    const mBack = $("stage2Backdrop");
    if (mBack) mBack.addEventListener("click", dismissStage2Modal);
  }

  async function init() {
    applyStatic();
    bindUi();
    buildSys();
    updateMicUi();
    tickClock();
    renderAlerts();
    renderRules();
    await loadConfig();
    openWizardIfFirstRun();      // B8: not awaited, the page goes on loading behind it
    await loadGate();            // the door camera's place: the door panel or the wall
    buildWall();
    renderKpis();
    renderSys();
    renderAlarmUi();     // camera names are known now (an alarm kept from before a reload)
    loadShifts();
    pollState();
    if (window.SayGuardStatus) window.SayGuardStatus.start({ api, getLang: () => lang });   // C4: the header light
    if (window.SayGuardIntegrations) {         // C6: where alerts are sent (web/integrations.js)
      window.SayGuardIntegrations.setup({
        api, h, getLang: () => lang, open: openStage2Modal,
        getZones: () => Object.keys((S.config && S.config.zones) || {}).map((k) => ({ key: k, label: zoneName(k) })),
      });
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
