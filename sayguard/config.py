"""Configuration loading.  Heavy artifacts (datasets, weights, clips, the event
database) live in a work directory outside the repo; SAYGUARD_WORK overrides it.

The base config (configs/*.yaml) ships with the program and is never edited while running.  What the
owner changes in the dashboard goes to a separate local.yaml, and only for a base config that asks for
it with `local_file: "@work/state-<name>/local.yaml"` (docs/INTERFACES.md, section 2):

  load_config(path)            the base file, with local.yaml merged over it
  read_local(cfg)              the saved settings only; {} when there are none
  update_local(cfg, fn)        fn edits the saved settings in place; SettingsOff without local_file
  effective(cfg)               the base file merged with the current local.yaml (no rebuild needed)
  apply_overrides(cfg, {...})  command-line overrides as dotted keys
  load_and_build(path, overrides, use_local=True) -> (cfg, pipeline)

Never build local.yaml from a loaded cfg: in memory every camera's `source` is its playable URL with
the decrypted password filled in (sayguard.cameras.source_for).  Settings reach the disk only through
update_local, from read_local() or the base file.  Never log a cfg.
"""
from __future__ import annotations

import copy
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger("sayguard.config")

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "configs" / "site.yaml"

REPLACE_RETRY_S = 2.0   # os.replace on Windows fails while a scanner or indexer has the file open
# keys a local.yaml never overrides: where the settings live, and site mode's calibrated cameras
_NEVER_FROM_LOCAL = ("local_file",)
_SITE_ONLY_FROM_BASE = ("cameras", "camera_next")

# One lock for every reader and writer of local.yaml in this process: no handle of ours is open while
# the file is replaced, and a read-modify-write never interleaves with another.
_local_lock = threading.RLock()


class SettingsOff(Exception):
    """The base config has no local_file, so nothing the owner changes can be saved.  create_app turns it
    into 409 with code settings_off, whichever package's write raised it."""

    def __init__(self, message: str = "this configuration does not save settings (no local_file)"):
        super().__init__(message)


class SettingsBusy(PermissionError):
    """local.yaml stayed locked by another program (a scanner, an editor) past the retries.  create_app turns
    it into 503 with code settings_busy and Retry-After; nothing was changed."""

    def __init__(self, message: str = "local.yaml is held open by another program"):
        super().__init__(message)


def work_dir() -> Path:
    return Path(os.environ.get("SAYGUARD_WORK", "D:/ugen-work"))


def resolve(path: str | os.PathLike, base: Path | None = None) -> Path:
    """Absolute paths stay; '@work/x' -> work_dir()/x; others are repo-relative."""
    s = str(path)
    if s.startswith("@work/"):
        return work_dir() / s[len("@work/"):]
    p = Path(s)
    return p if p.is_absolute() else (base or ROOT) / p


# ------------------------------------------------------------------------------------ local.yaml
def local_path(cfg: Mapping[str, Any]) -> Path | None:
    """Where this config saves settings, or None when it does not save any."""
    lf = cfg.get("local_file")
    return resolve(lf) if lf else None


def saves_settings(cfg: Mapping[str, Any]) -> bool:
    return bool(cfg.get("local_file"))


def hide_chip_numbers(cfg: Mapping[str, Any]) -> bool:
    """Whether the dashboard and the status page leave out the chip's numbers (frame rates, latencies, the load):
    measured chip numbers are never shown to others (AGENTS.md section 8, item 9; B16).  `dashboard.chip_numbers`
    is hide, show or auto (the default, also for any other value): auto hides them whenever a model of this config
    runs on the UGen300 (a `hailo` backend for the detector, the language model or speech; `clip_hailo` for the
    check), so the installed product.yaml hides them and the Stage I configs on a PC still show their estimates."""
    dash = cfg.get("dashboard")
    mode = str((dash.get("chip_numbers") if isinstance(dash, Mapping) else None) or "auto").strip().lower()
    if mode in ("hide", "show"):
        return mode == "hide"
    for key in ("detector", "llm", "asr", "verifier"):
        block = cfg.get(key)
        if isinstance(block, Mapping) and "hailo" in str(block.get("backend") or "").lower():
            return True
    return False


def deep_merge(base: Any, over: Any) -> Any:
    """Mappings merge key by key at every depth; a list or plain value in `over` replaces the base value
    whole (`cameras: []` means no cameras).  Neither argument is changed."""
    if isinstance(base, Mapping) and isinstance(over, Mapping):
        out = {k: copy.deepcopy(v) for k, v in base.items()}
        for k, v in over.items():
            out[k] = deep_merge(base[k], v) if k in base else copy.deepcopy(v)
        return out
    return copy.deepcopy(over)


def merge_local(base: Mapping[str, Any], local: Mapping[str, Any]) -> dict[str, Any]:
    """The base config with the saved settings merged over it."""
    local = {k: v for k, v in local.items() if k not in _NEVER_FROM_LOCAL}
    if base.get("site"):   # warehouse mode: the calibrated cameras come from the config file only
        local = {k: v for k, v in local.items() if k not in _SITE_ONLY_FROM_BASE}
    if "zones" in local:
        local = {**local, "zones": _usable_zones(local["zones"])}
    return deep_merge(dict(base), local)


_warned: set[str] = set()


def _warn_once(msg: str) -> None:
    """Every effective() call merges local.yaml again: one warning per distinct problem, not one per request."""
    if msg not in _warned:
        _warned.add(msg)
        log.warning("%s", msg)


def _usable_zones(zones: Any) -> dict[str, Any]:
    """local.yaml's `zones` (B12: zone names, {id: {zh, en}}) without what a hand edit broke.  The parser, the speech
    model's words and the rebuild read every zone as a mapping of text names, so:
    - an entry that is not a mapping ({yard: "Yard2"}) is left out, and the base zone stays;
    - a zh or en name that is not text ({yard: {zh: 123}}) is left out, the other keys stay.
    Each is logged once.  The merge stays key by key (B4): an id the base config does not have is still added."""
    if not isinstance(zones, Mapping):
        _warn_once("local.yaml: zones is not a mapping; the zone names in it are not used")
        return {}
    out: dict[str, Any] = {}
    for k, v in zones.items():
        if not isinstance(v, Mapping):
            _warn_once(f"local.yaml: zone {k} is not a mapping; its names are not used")
        else:
            bad = [n for n in ("zh", "en") if n in v and not isinstance(v[n], str)]
            if bad:
                _warn_once(f"local.yaml: zone {k}: {', '.join(bad)} is not text and is not used")
            out[k] = {n: x for n, x in v.items() if n not in bad}
    return out


# local.yaml set aside since the last successful write, per file: a damaged file found by a read while
# running (not only at load) still shows in config_state (local_error), until the next save
_set_aside_errors: dict[str, str] = {}


def _set_aside(path: Path, why: str) -> str:
    """Rename an unreadable local.yaml to local.yaml.bad-<time>[-n]; returns the message config_state shows.
    Retried while another program holds the file; if it still cannot be moved, SettingsBusy: the damaged file
    is never treated as "no settings", which would let the next save write over it with no copy left."""
    stamp = int(time.time())
    bad = path.with_name(f"{path.name}.bad-{stamp}")
    n = 0
    while bad.exists():                 # a second damaged file within the same second keeps the first
        n += 1
        bad = path.with_name(f"{path.name}.bad-{stamp}-{n}")
    deadline = time.monotonic() + REPLACE_RETRY_S
    while True:
        try:
            os.replace(path, bad)
            break
        except PermissionError as e:
            if time.monotonic() >= deadline:
                log.error("%s could not be read (%s) and could not be set aside: %s", path.name, why, e)
                raise SettingsBusy(f"{path.name} is damaged and held open by another program") from e
            time.sleep(0.05)
    msg = f"{path.name} could not be read ({why}); it was set aside as {bad.name} and the base config is used"
    log.error("%s", msg)
    _set_aside_errors[str(path)] = msg
    return msg


def local_error(cfg: Mapping[str, Any]) -> str | None:
    """Why the saved settings were set aside, until they are saved again; None normally."""
    path = local_path(cfg)
    return _set_aside_errors.get(str(path)) if path is not None else None


def _replace_retrying(tmp: Path, path: Path) -> None:
    """os.replace, retried for REPLACE_RETRY_S while another program holds the file; the temporary file
    is removed when it still fails."""
    deadline = time.monotonic() + REPLACE_RETRY_S
    while True:
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            time.sleep(0.05)


def _write_bytes_durably(path: Path, data: bytes) -> None:
    """A temporary file next to `path`, flushed to disk, then moved over it: a power cut leaves the old file
    or the new one, never an empty one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _replace_retrying(tmp, path)


def _read_bytes_retrying(path: Path) -> bytes | None:
    """The file's bytes, None when there is none; retried while another program holds it, then SettingsBusy."""
    deadline = time.monotonic() + REPLACE_RETRY_S
    while True:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
        except PermissionError as e:
            if time.monotonic() >= deadline:
                raise SettingsBusy() from e
            time.sleep(0.05)


def _read_local_file(path: Path) -> tuple[dict[str, Any], str | None]:
    """(settings, error).  A missing file is no settings.  One that is not a YAML mapping is set aside.
    SettingsBusy when another program keeps it locked: never taken for "no settings", or the next save
    would write the base list over the owner's cameras."""
    with _local_lock:
        raw = _read_bytes_retrying(path)
        if raw is None:
            return {}, None
        try:
            data = yaml.safe_load(raw.decode("utf-8-sig"))
        except (yaml.YAMLError, UnicodeDecodeError) as e:
            return {}, _set_aside(path, type(e).__name__)
        if data is None:
            return {}, None
        if not isinstance(data, dict):
            return {}, _set_aside(path, f"top level is a {type(data).__name__}, not a mapping")
        return data, None


def _write_local_file(path: Path, data: Mapping[str, Any]) -> None:
    """UTF-8 YAML, keys in their order, written to a temporary file and moved over the old one.
    SettingsBusy when another program holds the file past the retries."""
    text = yaml.safe_dump(dict(data), allow_unicode=True, sort_keys=False, default_flow_style=False)
    try:
        _write_bytes_durably(path, text.encode("utf-8"))
    except PermissionError as e:
        raise SettingsBusy() from e
    _set_aside_errors.pop(str(path), None)


def read_local(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """The saved settings only; {} when this config saves none or nothing is saved yet."""
    path = local_path(cfg)
    if path is None:
        return {}
    return _read_local_file(path)[0]


def update_local(cfg: Mapping[str, Any], fn: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    """Let fn change the saved settings in place, then write them back atomically.  Keys fn does not touch
    are kept.  One writer at a time in this process.  If fn raises, nothing is written."""
    path = local_path(cfg)
    if path is None:
        raise SettingsOff()
    with _local_lock:
        data, _ = _read_local_file(path)
        fn(data)
        _write_local_file(path, data)
        return copy.deepcopy(data)


_MISSING = object()


def undo_local(cfg: Mapping[str, Any], before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
    """Take a change back out of local.yaml: every top-level key whose value differs between `before` and
    `after` (what update_local returned) gets its `before` value again, or is removed if it had none.
    Other keys are left as they are now, so a write that landed in between (another package's setting)
    is kept.  OSError (SettingsBusy) when the file stays held."""
    changed = [k for k in {*before, *after} if before.get(k, _MISSING) != after.get(k, _MISSING)]

    def put_back(d: dict[str, Any]) -> None:
        for k in changed:
            if k in before:
                d[k] = copy.deepcopy(before[k])
            else:
                d.pop(k, None)

    update_local(cfg, put_back)


_base_cache: dict[str, tuple[int, dict[str, Any]]] = {}


def read_base(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """The base config file as written (no local.yaml, no filled-in sources).  A cfg made in memory, without
    a _path, is its own base.  A base file that has gone away raises (OSError): falling back to the loaded
    cfg would hand on the playable URLs, passwords included."""
    p = cfg.get("_path")
    if not p:
        return {k: copy.deepcopy(v) for k, v in cfg.items() if not str(k).startswith("_")}
    mtime = Path(p).stat().st_mtime_ns
    hit = _base_cache.get(p)
    if hit is None or hit[0] != mtime:
        hit = (mtime, _read_yaml(Path(p)))
        _base_cache[p] = hit
    return copy.deepcopy(hit[1])


def effective(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """The base config merged with the current local.yaml: for settings that change without a rebuild
    (shifts, notify, alarm, lan; API keys are read from local.yaml only, see auth.api_keys).  Read again on
    every call, so a write through update_local is seen at once.  Cameras here carry password_enc, never a
    usable URL."""
    with _local_lock:
        return merge_local(read_base(cfg), read_local(cfg))


# ------------------------------------------------------------------------------------ loading
def _read_yaml(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: the top level must be a mapping")
    return data


def load_config(path: str | os.PathLike | None = None, use_local: bool = True) -> dict[str, Any]:
    """The base config, with local.yaml merged over it when the base sets local_file (and use_local).

    Every camera's `source` is filled in, in memory only, by sayguard.cameras.source_for: a branded
    camera's URL is built from its template, the stored password is decrypted.  A camera whose password
    cannot be decrypted on this PC keeps its place with source None and needs_password True.
    A local.yaml that cannot be read is set aside; cfg["_local_error"] then says so (config_state)."""
    cfg_path = Path(path) if path else DEFAULT_CONFIG
    cfg = _read_yaml(cfg_path)
    local_error = None
    if use_local and cfg.get("local_file"):
        with _local_lock:
            local, local_error = _read_local_file(resolve(cfg["local_file"]))
        cfg = merge_local(cfg, local)
    cfg["_path"] = str(cfg_path)
    if local_error:
        cfg["_local_error"] = local_error
    if not cfg.get("cameras"):          # missing or empty (`cameras:` alone is None): zero cameras is valid
        cfg["cameras"] = []
    elif not isinstance(cfg["cameras"], list):
        raise ValueError(f"{cfg_path.name}: cameras must be a list")
    # Only cameras saved through the API (a brand, a stored password, {user}/{password} in the URL) need their
    # source filled in; the Stage I and evaluation configs never import the web stack (FastAPI, OpenCV) here.
    if any(_needs_fill(c) for c in cfg["cameras"]):
        from .cameras import fill_sources
        fill_sources(cfg)
    return cfg


def _needs_fill(cam: Any) -> bool:
    if not isinstance(cam, dict):
        return False
    src = str(cam.get("source") or "")
    return bool(cam.get("brand") or cam.get("password_enc") or "{user}" in src or "{password}" in src)


def apply_overrides(cfg: dict[str, Any], overrides: Mapping[str, Any] | None) -> dict[str, Any]:
    """{"detector.backend": "hailo"} -> cfg["detector"]["backend"] = "hailo" (in place; returns cfg)."""
    for key, value in (overrides or {}).items():
        *parents, last = str(key).split(".")
        d = cfg
        for p in parents:
            nxt = d.get(p)
            if not isinstance(nxt, dict):
                nxt = d[p] = {}
            d = nxt
        d[last] = value
    return cfg


def load_and_build(config_path: str | os.PathLike | None, overrides: Mapping[str, Any] | None = None,
                   use_local: bool = True):
    """(cfg, pipeline): load the config (without local.yaml when use_local is false), apply the
    command-line overrides, check the camera list and build the pipeline (not started).  Raises if any
    of it fails; it has no fallback of its own (the caller decides, docs/INTERFACES.md section 2)."""
    cfg = apply_overrides(load_config(config_path, use_local=use_local), overrides)
    from .cameras import check_camera_list
    from .pipeline import make_pipeline
    check_camera_list(cfg)
    return cfg, make_pipeline(cfg)
