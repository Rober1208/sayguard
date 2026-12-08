"""The plain-language status page for the site owner (C4, #47): GET /api/status/plain?lang=zh|en.

It reads the same dict as /api/state (state.build_state, docs/INTERFACES.md sections 6 and 7) and turns
every problem into one sentence and one thing the owner can do, in Chinese or English.  The codes and
their levels are in codes.py; the words are here (INTERFACES section 6, "C4 writes the words").

The answer keeps the shape the dashboard already draws (level, summary, camera_summary, chip_summary,
issues, actions) and adds `items`: one entry per problem with its component, code, level, text and action,
so a test or a script does not have to parse sentences.  `level` is the overall light.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import codes
from .config import hide_chip_numbers, saves_settings, work_dir

LANGS = ("zh", "en")
DISK_WARN_GB = 10.0      # less free space than this on the data disk: "warning"
DISK_ERROR_GB = 2.0      # and less than this: "error" (events, snapshots and logs cannot be written)

router = APIRouter()


def pick_lang(raw: str | None) -> str:
    """"zh" or "en" from the ?lang= value ("zh-TW", "zh-Hant-TW" and "EN-us" are accepted); no value is "zh",
    which is what the dashboard showed before this page spoke English.  Anything else is a ValueError."""
    if raw is None or raw.strip() == "":
        return "zh"
    base = raw.strip().lower().split("-")[0].split("_")[0]
    if base not in LANGS:
        raise ValueError(f"unsupported lang {raw!r}: use zh or en")
    return base


# ---- the words: {code: {lang: (what is wrong, what the owner can do)}} ----

_DETECTOR = {
    codes.LOADING: {
        "zh": ("UGen300 正在準備（載入模型或驅動程式）。", "請稍等一兩分鐘，通常會自己恢復；超過五分鐘請重新插拔 UGen300 的 Type-C 線。"),
        "en": ("The UGen300 is getting ready (loading the model or its driver).",
               "Wait a minute or two; it normally clears by itself. After five minutes, unplug and replug the UGen300's Type-C cable.")},
    codes.NO_RUNTIME: {
        "zh": ("UGen300 的驅動程式還沒裝（這台電腦找不到 HailoRT）。",
               "請用 SayGuard 安裝程式的「安裝驅動」步驟安裝（Windows 會問一次是否信任 Hailo，請按「安裝」），裝好後重新啟動 SayGuard。"),
        "en": ("The UGen300's driver is not installed (this PC has no HailoRT).",
               "Run the driver step of the SayGuard installer (Windows asks once whether to trust Hailo: choose Install), then restart SayGuard.")},
    codes.NO_DRIVER: {
        "zh": ("HailoRT 已安裝，但 UGen300 的 USB 驅動程式或 Hailo 服務沒有在運作。",
               "請重新執行 SayGuard 安裝程式的「安裝驅動」步驟，或重新啟動這台電腦。"),
        "en": ("HailoRT is installed, but the UGen300's USB driver or the Hailo service is not running.",
               "Run the driver step of the SayGuard installer again, or restart this PC.")},
    codes.UNPLUGGED: {
        "zh": ("找不到 UGen300。", "請確認 Type-C 線兩端都插妥，換一個 USB 埠試試；插好後等約 15 秒，系統會自己重新連線。"),
        "en": ("No UGen300 found.", "Check that the Type-C cable is firmly plugged in at both ends, or try another USB port. SayGuard reconnects by itself about 15 seconds later.")},
    codes.BUSY: {
        "zh": ("UGen300 目前被別的程式使用。", "請關掉其他使用 UGen300 的程式；SayGuard 會自動重試。"),
        "en": ("Another program is using the UGen300.", "Close the other program that uses the UGen300. SayGuard tries again by itself.")},
    codes.NO_MODEL: {
        "zh": ("找不到偵測用的模型檔。", "請確認安裝時放好的模型檔還在（資料夾 models），或重新執行 SayGuard 安裝程式修復，再重新啟動 SayGuard。"),
        "en": ("The detection model file is missing.", "Check that the model files the installer put in the models folder are still there, or repair SayGuard with its installer, then restart SayGuard.")},
    codes.FAULT: {
        "zh": ("UGen300 暫時沒有回應，系統正在重新連線。", "請稍等；若一直沒恢復，請重新插拔 UGen300 的 Type-C 線。"),
        "en": ("The UGen300 stopped answering; SayGuard is reconnecting.", "Wait a moment. If it does not come back, unplug and replug the Type-C cable.")},
    codes.ERROR: {
        "zh": ("偵測發生未預期的錯誤。", "請重新啟動 SayGuard；仍然發生請把狀態頁的詳細訊息告訴技術支援。"),
        "en": ("Detection hit an unexpected error.", "Restart SayGuard. If it happens again, give the detail on this page to support.")},
}

# The optional parts (second check, speech, language model): detection and alerts keep working without them.
_NAMES = {
    "verifier": {"zh": "複核（二次確認警報）", "en": "The second check of alerts"},
    "asr": {"zh": "語音辨識", "en": "Speech recognition"},
    "llm": {"zh": "語言模型", "en": "The language model"},
}
_NAMES_MID = {
    "verifier": {"zh": "複核（二次確認警報）", "en": "the second check of alerts"},
    "asr": {"zh": "語音辨識", "en": "speech recognition"},
    "llm": {"zh": "語言模型", "en": "the language model"},
}
_OPTIONAL_TEXT = {
    codes.LOADING: {"zh": ("{n}正在載入。", "請稍等，通常會自己恢復。"),
                    "en": ("{N} is loading.", "Wait a moment; it normally clears by itself.")},
    codes.NO_RUNTIME: {"zh": ("{n}需要的軟體還沒安裝。", "偵測和警報不受影響；需要時請重新執行 SayGuard 安裝程式。"),
                       "en": ("The software {n} needs is not installed.", "Detection and alerts are not affected. Run the SayGuard installer again when you need it.")},
    codes.NO_DRIVER: {"zh": ("{n}用到的 UGen300 驅動程式沒有在運作。", "請先處理上面的 UGen300 問題。"),
                      "en": ("The UGen300 driver {n} uses is not running.", "Fix the UGen300 item above first.")},
    codes.UNPLUGGED: {"zh": ("{n}需要 UGen300，但找不到它。", "請先處理上面的 UGen300 問題。"),
                      "en": ("{N} needs the UGen300, which was not found.", "Fix the UGen300 item above first.")},
    codes.BUSY: {"zh": ("{n}要用的 UGen300 正被別的程式佔用。", "稍後會自動重試。"),
                 "en": ("The UGen300 that {n} needs is in use by another program.", "It tries again by itself.")},
    codes.NO_MODEL: {"zh": ("{n}需要的模型檔找不到。", "偵測和警報不受影響；請重新執行 SayGuard 安裝程式修復。"),
                     "en": ("A model file {n} needs is missing.", "Detection and alerts are not affected. Repair SayGuard with its installer.")},
    codes.FAULT: {"zh": ("{n}用的 UGen300 暫時沒有回應。", "會自動重新連線，請稍等。"),
                  "en": ("The UGen300 that {n} uses stopped answering.", "It reconnects by itself; wait a moment.")},
    codes.UNREACHABLE: {"zh": ("{n}的伺服器沒有回應。", "偵測和警報不受影響；口述訂規則會改用內建的簡單解析。請確認語言模型服務有啟動。"),
                        "en": ("The server of {n} does not answer.", "Detection and alerts are not affected; spoken rules use the built-in simple parser. Check that the language model service is running.")},
    codes.ERROR: {"zh": ("{n}發生錯誤。", "偵測和警報不受影響；重新啟動 SayGuard 後仍發生，請聯絡技術支援。"),
                  "en": ("{N} hit an error.", "Detection and alerts are not affected. If it happens again after a restart, contact support.")},
}

# On the chip (backend hailo) the speech and language models are Hailo GenAI files that the installer does not carry
# (their licence): name the file, where to get it and where it goes.
_STICK_GENAI = r"models\genai"
_GENAI_DIR = r"C:\ProgramData\SayGuard\models\genai"
_GENAI_MISSING = {
    "asr": {"zh": ("語音辨識的模型檔 Whisper-Small.hef 找不到。",
                   f"偵測和警報不受影響，只是還不能用講的訂規則。請從 SayGuard 安裝隨身碟的 {_STICK_GENAI} 資料夾，"
                   f"把 Hailo GenAI 模型檔複製到 {_GENAI_DIR}，再重新啟動 SayGuard。"),
            "en": ("The speech model file Whisper-Small.hef is missing.",
                   "Detection and alerts are not affected; you just cannot speak a rule yet. Copy the Hailo GenAI model files from "
                   f"the {_STICK_GENAI} folder of the SayGuard install USB stick to {_GENAI_DIR} and restart SayGuard.")},
    "llm": {"zh": ("語言模型的模型檔 Qwen2.5-1.5B-Instruct.hef 找不到。",
                   f"偵測和警報不受影響；口述訂規則會改用內建的簡單解析。請從 SayGuard 安裝隨身碟的 {_STICK_GENAI} 資料夾，"
                   f"把 Hailo GenAI 模型檔複製到 {_GENAI_DIR}，再重新啟動 SayGuard。"),
            "en": ("The language model file Qwen2.5-1.5B-Instruct.hef is missing.",
                   "Detection and alerts are not affected; spoken rules use the built-in simple parser. Copy the Hailo GenAI model files from "
                   f"the {_STICK_GENAI} folder of the SayGuard install USB stick to {_GENAI_DIR} and restart SayGuard.")},
}

_CAMERA = {
    "connecting": {"zh": ("正在連線。", "請稍等幾秒；超過一分鐘請檢查攝影機的電源和網路線。"),
                   "en": ("is connecting.", "Wait a few seconds. After a minute, check the camera's power and network cable.")},
    "lost": {"zh": ("的畫面中斷了，正在重新連線。", "請檢查攝影機的網路線、PoE 交換機的埠和電源；恢復後會自動接上。"),
             "en": ("lost its picture; SayGuard is reconnecting.", "Check the camera's network cable, the PoE switch port and the power. It reconnects by itself.")},
    "cannot_open": {"zh": ("打不開：位址、帳號密碼可能不對，或攝影機沒開機。", "請確認攝影機有開機，再到「新增攝影機」核對位址、帳號和密碼。"),
                    "en": ("cannot be opened: the address, user or password may be wrong, or the camera is off.", "Check that the camera is on, then check its address, user and password under Add camera.")},
    "needs_password": {"zh": ("的密碼在這台電腦上讀不出來。", "請到攝影機設定重新輸入這支攝影機的密碼。"),
                       "en": ("has a saved password that this PC cannot read.", "Open the camera's settings and enter its password again.")},
}

_CONFIG = {
    codes.ERROR: {"zh": ("設定檔有問題，系統改用預設設定。", "請到設定精靈確認攝影機和規則，必要時重新儲存設定。"),
                  "en": ("The settings file had a problem and SayGuard fell back to the defaults.", "Open the setup wizard and check the cameras and rules; save the settings again if needed.")},
}

_NOTIFY = {
    "failed": {"zh": ("警報出口「{name}」上一次送出失敗（{why}）。", "請確認接收的電腦有開機、網路通，網址沒有打錯；到「整合」按該出口的「測試」再試一次。"),
               "en": ("The alert output \"{name}\" failed on its last send ({why}).", "Check that the receiving PC is on and reachable and that the address is right; press Test on that output in Integrations to try again.")},
    "needs_secret": {"zh": ("警報出口「{name}」的網址在這台電腦上讀不出來，已暫停。", "請到「整合」重新輸入這個出口的網址。"),
                     "en": ("The address of the alert output \"{name}\" cannot be read on this PC; it is paused.", "Open Integrations and enter this output's address again.")},
}

_DISK = {
    "zh": ("資料硬碟剩下 {gb:.1f} GB，快滿了。", "請清出空間（刪掉不要的檔案），否則警報紀錄和截圖可能存不下。"),
    "en": ("Only {gb:.1f} GB is free on the data disk.", "Free some space (delete files you do not need), or alert records and snapshots may not be saved."),
}


def _free_gb() -> float | None:
    try:
        return shutil.disk_usage(work_dir()).free / 2 ** 30
    except OSError:
        return None


def _item(component: str, code: str, level: str, text: str, action: str, **extra) -> dict:
    return {"component": component, "code": code, "level": level, "text": text, "action": action, **extra}


def _component_items(s: dict, lang: str) -> list[dict]:
    items: list[dict] = []
    det = s.get("detector_state") or {}
    dcode = det.get("code")
    if dcode in _DETECTOR:
        text, action = _DETECTOR[dcode][lang]
        items.append(_item("detector", dcode, codes.level(dcode, "detector"), text, action))
    elif dcode not in (None, codes.OK, codes.IDLE, codes.DISABLED):   # a code with no words of its own is an error
        text, action = _DETECTOR[codes.ERROR][lang]
        items.append(_item("detector", dcode, "error", text, action))
    for comp in ("verifier", "asr", "llm"):
        part = s.get(comp)
        code = part.get("code") if isinstance(part, dict) else None
        if code == codes.NO_MODEL and comp in _GENAI_MISSING and part.get("backend") == "hailo":
            text, action = _GENAI_MISSING[comp][lang]
            items.append(_item(comp, code, codes.level(code, comp), text, action))
        elif code in _OPTIONAL_TEXT:
            text, action = _OPTIONAL_TEXT[code][lang]
            items.append(_item(comp, code, codes.level(code, comp), text.format(n=_NAMES_MID[comp][lang], N=_NAMES[comp][lang]), action))
    cfg = s.get("config_state") or {}
    if cfg.get("code") in _CONFIG:
        text, action = _CONFIG[cfg["code"]][lang]
        items.append(_item("config", cfg["code"], codes.level(cfg["code"]), text, action))
    for cid, cam in (s.get("cameras") or {}).items():
        reason = cam.get("reason")
        if not cam.get("online") and reason in _CAMERA:
            text, action = _CAMERA[reason][lang]
            name = cam.get("name") or cid
            label = f"{name}" if lang == "zh" else f"Camera {name}"
            sep = "" if lang == "zh" else " "
            lvl = "warning" if reason in ("connecting", "lost") else "error"
            items.append(_item("camera", reason, lvl, f"{label}{sep}{text}", action, camera=cid))
    for out in s.get("notify") or []:                      # C6: each alert output's last send
        key = "needs_secret" if out.get("needs_secret") else "failed" if out.get("last_result") == "failed" else None
        if key:
            text, action = _NOTIFY[key][lang]
            items.append(_item("notify", key, "warning", text.format(name=out.get("name") or out.get("id"),
                                                                     why=out.get("last_error") or "?"), action,
                               output=out.get("id")))
    gb = _free_gb()
    if gb is not None and gb < DISK_WARN_GB:
        text, action = _DISK[lang]
        items.append(_item("disk", "low_disk", "error" if gb < DISK_ERROR_GB else "warning", text.format(gb=gb), action))
    return items


def _chip_summary(pipe, s: dict, lang: str, items: list[dict]) -> tuple[str, list[str]]:
    """One sentence on the UGen300 and the actions only it needs.  The detector's own code decides, not the
    detector's name: a UGen300 that is not plugged in must not read as "accelerating" (the draft did)."""
    det_name = str(getattr(getattr(pipe, "detector", None), "name", "")).lower()
    dcode = (s.get("detector_state") or {}).get("code")
    on_chip = "hailo" in det_name or bool((s.get("chip") or {}).get("users"))
    load_pct = (s.get("hailo") or {}).get("load_batch8_pct")
    cfg = getattr(pipe, "cfg", None)
    if isinstance(cfg, dict) and hide_chip_numbers(cfg):
        load_pct = False         # B16: the chip's numbers are not shown, not even the load estimate
    if on_chip:
        if dcode not in (None, codes.OK, codes.IDLE):
            own = next((i for i in items if i["component"] == "detector"), None)
            text = own["text"] if own else ""
            return (f"UGen300 目前無法使用：{text}" if lang == "zh" else f"The UGen300 cannot be used right now: {text}"), []
        if load_pct is False:
            text = "ASUS UGen300 (Hailo-10H) 加速運作中。" if lang == "zh" else "The ASUS UGen300 (Hailo-10H) is accelerating detection."
        elif lang == "zh":
            load = f"晶片負載估計約 {load_pct:.0f}%" if isinstance(load_pct, (int, float)) else "晶片負載無法估計"
            text = f"ASUS UGen300 (Hailo-10H) 加速運作中，{load}。"
        else:
            load = f"estimated chip load about {load_pct:.0f}%" if isinstance(load_pct, (int, float)) else "chip load cannot be estimated"
            text = f"The ASUS UGen300 (Hailo-10H) is accelerating detection; {load}."
        if (s.get("chip") or {}).get("generating"):
            text += "（AI 正在起草規則，偵測會稍慢一下。）" if lang == "zh" else " (The AI is drafting a rule, so detection is a little slower for a moment.)"
        return text, []
    if lang == "zh":
        where = "主機 GPU (CUDA)" if "cuda" in det_name else "主機 CPU"
        return (f"目前以{where}執行即時 AI 判斷，未使用 UGen300 晶片。",
                ["若有連接 ASUS UGen300，請確認 Type-C 線已插妥並安裝驅動程式。"])
    where = "this PC's GPU (CUDA)" if "cuda" in det_name else "this PC's CPU"
    return (f"Detection runs on {where}; the UGen300 is not used.",
            ["If an ASUS UGen300 is connected, check the Type-C cable and install the driver."])


def build_plain_status(pipe, s: dict, lang: str = "zh") -> dict:
    """The plain status for the pipe and its status dict `s` (the dict of /api/state, or just pipe.status()
    plus llm_online, as the first version took it).  Missing parts of `s` are left out of the answer."""
    from . import server as _server      # the open-vocabulary helpers still live there (A4)
    issues: list[str] = []
    actions: list[str] = []
    zh = lang == "zh"
    cams = s.get("cameras", {})
    total_cams = len(cams)
    online_cams = sum(1 for c in cams.values() if c.get("online"))
    if total_cams == 0:
        # B6 (#33): the dashboard adds cameras when this configuration saves settings (local_file) outside
        # warehouse mode; otherwise the cameras come from the configuration file only.
        cfg = getattr(pipe, "cfg", None) or {}
        cfg_name = Path(str(cfg.get("_path") or "configs/site.yaml")).name
        issues.append("尚未設定任何攝影機。" if zh else "No camera is set up yet.")
        if cfg.get("site"):         # warehouse mode: cameras calibrated on the floor plan, in the config file only
            actions.append(
                f"倉儲模式的攝影機在平面圖上校正過，由設定檔 {cfg_name} 決定；請在設定檔加入攝影機並校正，再重新啟動 SayGuard。" if zh else
                f"In warehouse mode the cameras are calibrated on the floor plan and come from the file {cfg_name}: add and calibrate them there, then restart SayGuard.")
        elif saves_settings(cfg):
            actions.append(
                "按「即時影像」區的「新增攝影機」：選品牌、填 IP、帳號密碼和通道，測試連線成功後取名、選區域再加入（「設定精靈」的第 2 步也可以）。" if zh else
                "Press Add camera in the live view: choose the brand, enter the IP, user, password and channel, test the connection, then name it, pick an area and add it (step 2 of the setup wizard does the same).")
        else:
            actions.append(
                f"這份設定不會存檔，攝影機由設定檔 {cfg_name} 的 cameras 清單決定：可先用「設定精靈」測試連線、確認串流網址，再把攝影機寫進設定檔並重新啟動 SayGuard。" if zh else
                f"These settings are not saved; the cameras come from the cameras list in {cfg_name}. Test the connection in the setup wizard, then write the camera into that file and restart SayGuard.")
    elif online_cams < total_cams:
        offline = [cid for cid, c in cams.items() if not c.get("online")]
        issues.append(f"共有 {len(offline)} 支攝影機連線中斷（{', '.join(offline)}）。" if zh else
                      f"{len(offline)} camera(s) lost their connection ({', '.join(offline)}).")
        actions.append("請檢查斷線攝影機之網路線、PoE 交換機埠號與電源供應。" if zh else
                       "Check the network cable, the PoE switch port and the power of the cameras that dropped.")

    items = _component_items(s, lang)
    chip_status, chip_actions = _chip_summary(pipe, s, lang, items)
    actions.extend(chip_actions)

    # the language model: the first version's line is kept when only "online" is known (a stand-in status dict)
    llm_code = (s.get("llm") or {}).get("code") if isinstance(s.get("llm"), dict) else None
    if not s.get("llm_online", False) and llm_code is None:
        issues.append("本機語言模型 (Ollama) 目前未連線。" if zh else "The local language model (Ollama) is not connected.")
        actions.append("如需用語音訂定新規則，請確認已啟動本機 Ollama 服務。現有安全規則仍正常運作。" if zh else
                       "To say new rules aloud, check that the local Ollama service is running. The safety rules you already have keep working.")

    # open vocabulary (new objects spoken in a rule): the sentences are fixed, one for each reason, and do not repeat the
    # exception name, which stays in /api/state; a path in it would show this PC's folders.
    ov_status = s.get("open_vocab", {})
    from .rules.model import canon_label, detector_labels
    det_labels = _server._native_objects(pipe)
    not_native = [c for c in ov_status.get("classes") or []
                  if not any(lbl in det_labels for lbl in detector_labels(canon_label(c)))]
    if not _server._ov_usable(pipe):
        if not getattr(pipe, "_ov_enabled", True):            # switched off in the configuration
            actions.append("新物件偵測 (YOLO-World)：已在設定中停用（open_vocab.enabled 為 false），所以還不能偵測口述的新物件。" if zh else
                           "New-object detection (YOLO-World) is switched off in the settings (open_vocab.enabled is false), so spoken new objects cannot be detected yet.")
        else:                                                  # no_runtime: not installed, or installed but cannot be loaded
            actions.append("新物件偵測 (YOLO-World)：這台設備沒有安裝或無法載入 PyTorch 或 ultralytics，所以還不能偵測口述的新物件。" if zh else
                           "New-object detection (YOLO-World): PyTorch or ultralytics is not installed or cannot be loaded on this device, so spoken new objects cannot be detected yet.")
        if not_native:
            issues.append("部分口述新物件規則目前無法偵測（這台設備還不支援這種物件）。" if zh else
                          "Some spoken new-object rules cannot be detected yet (this device does not support those objects).")
    elif not_native and ov_status.get("code") in (codes.NO_MODEL, codes.ERROR):
        issues.append("部分口述新物件規則目前無法偵測（新物件偵測 YOLO-World 載入失敗）。" if zh else
                      "Some spoken new-object rules cannot be detected yet (loading the new-object detector YOLO-World failed).")
        if ov_status.get("code") == codes.NO_MODEL:
            actions.append("新物件偵測 (YOLO-World)：找不到它需要的檔案（模型檔，或 PyTorch 的元件），口述的新物件規則在補齊並重新啟動 SayGuard 之前不會觸發。" if zh else
                           "New-object detection (YOLO-World): a file it needs (a model file or a PyTorch part) is missing; spoken new-object rules do not fire until it is added and SayGuard is restarted.")
        else:
            actions.append("新物件偵測 (YOLO-World)：載入或執行失敗，系統會自動重試；恢復之前口述的新物件規則不會觸發。一直失敗時，請確認 PyTorch 安裝完整。" if zh else
                           "New-object detection (YOLO-World): loading or running failed and SayGuard tries again by itself; until then spoken new-object rules do not fire. If it keeps failing, check that PyTorch is fully installed.")

    # the problems found by code (one sentence and one action each) join the lists the dashboard draws
    for it in items:
        if it["level"] != "ok":
            issues.append(it["text"])
            if it["action"] not in actions:
                actions.append(it["action"])

    # A camera that is down is an error (the first version's rule), unless every one that is down is only connecting
    # or has just lost its picture and reconnects by itself: at start-up the light must not flash red.
    down = [c for c in cams.values() if not c.get("online")]
    soft = bool(down) and all(c.get("reason") in ("connecting", "lost") for c in down)
    legacy = ("warning" if soft else "error") if online_cams < total_cams else "warning" if issues else "ok"
    level = codes.worst_level([legacy] + [it["level"] for it in items])
    if level == "ok":
        summary = "系統狀態健全，所有防護規則持續監控中。" if zh else "SayGuard is healthy and every safety rule is being watched."
    elif level == "error":
        summary = "系統運作中，但有項目需要您處理。" if zh else "SayGuard is running, but something needs you."
    else:
        summary = "系統運作中，但有部分項目需要注意。" if zh else "SayGuard is running, but some items need attention."
    out = {
        "lang": lang,
        "level": level,
        "summary": summary,
        "camera_summary": f"攝影機連線: {online_cams}/{total_cams} 上線" if zh else f"Cameras online: {online_cams}/{total_cams}",
        "chip_summary": chip_status,
        "issues": issues,
        "actions": actions,
        "items": items,
    }
    gb = _free_gb()
    if gb is not None:
        out["disk_free_gb"] = round(gb, 1)
    return out


@router.get("/api/status/plain")
async def plain_status(request: Request, lang: str | None = None):
    from .runtime import current
    from .state import build_state
    try:
        language = pick_lang(lang)
    except ValueError as e:
        raise HTTPException(400, str(e))
    app = request.app
    rt = current(app)
    if rt is None:
        raise HTTPException(503, "SayGuard is starting")
    s = await run_in_threadpool(build_state, app)       # the same dict /api/state returns
    return await run_in_threadpool(build_plain_status, rt.pipe, s, language)
