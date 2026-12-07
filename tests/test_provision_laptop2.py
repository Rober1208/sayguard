"""C10 (#52): tools/demo/provision_laptop2.ps1, the record of how demo laptop 2 is set up.

The power, network and Windows Update steps change a real Windows PC and are not run here (they were not re-imaged either:
the issue does not ask for it).  What runs here, in PowerShell (7 on CI, Windows PowerShell on a dev PC), is the part that decides
which files go onto the product: the SHA-256 checks of the stick and the pinned CLIP encoder.  -DryRun changes nothing.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path, PureWindowsPath

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "demo" / "provision_laptop2.ps1"
SHELL = shutil.which("pwsh") or shutil.which("powershell")
needs_shell = pytest.mark.skipif(not SHELL, reason="no PowerShell on this machine")
CLIP_SHA = "4ea51e507d5eea76308280b36c4fe5a79508a8f73f7e18dc8a9d06e189a455ec"
FILES = {"SayGuard_Setup_0.1.0.exe": b"setup", "UGen300_driver.zip": b"asus zip", "models/helmet_yolov8s.hef": b"detector", "models/clip_vit_b_32.hef": b"clip made up",
         "models/helmet_probe.npz": b"probe", "models/genai/qwen.hef": b"llm", "configs/demo.yaml": b"demo: 13 streams"}

DEMO_USES = {
    "models/genai/Qwen2.5-1.5B-Instruct.hef": "language model",
    "models/genai/Whisper-Small.hef": "speech recognition",
    "configs/demo.yaml": "the demo configuration (13 streams from laptop 1, 3 local recordings)",
    **{f"data/videos/site/Warehouse_010/Camera_{i:04d}.mp4": "local recording of the demo (Warehouse_010)" for i in (0, 5, 10)},
}
FULL_STICK = dict.fromkeys(DEMO_USES, b"demo fixture") | FILES


def make_stick(tmp_path, *, files=FILES, drop=(), unlisted=(), wrong=()):
    stick = tmp_path / "stick"
    lines = []
    for rel, data in files.items():
        if rel in drop:
            continue
        f = stick / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        if rel in unlisted:
            continue
        sha = hashlib.sha256(b"something else" if rel in wrong else data).hexdigest()
        lines.append(f"{sha}  {rel}")
    (stick / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="ascii")
    return stick


@pytest.fixture(autouse=True)
def _own_programdata(tmp_path, monkeypatch):
    # The script reads %ProgramData%\SayGuard.  On a PC where SayGuard is installed (laptop 2 itself) that folder is
    # readable by administrators only, and the tests would read the real installation: each test gets an empty one.
    monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))


def run(stick, *args, clip=None):
    clip = clip or hashlib.sha256(FILES["models/clip_vit_b_32.hef"]).hexdigest()
    p = subprocess.run([SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-Stick", str(stick),
                        "-ClipSha256", clip, *args], capture_output=True, text=True, timeout=180)
    return p.returncode, p.stdout + p.stderr


def test_the_script_is_ascii_and_pins_the_clip_encoder():
    data = SCRIPT.read_bytes()
    assert all(b < 128 for b in data)
    assert CLIP_SHA in data.decode("ascii")          # A4's rebuild, as written in the issue and in docs/results/clip_hef_int8.json
    assert not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", data.decode("ascii").replace("192.0.2.", "").replace("127.0.0.1", "")), "an address"


def test_the_pinned_hash_is_the_one_the_results_file_records():
    text = (ROOT / "docs" / "results" / "clip_hef_int8.json").read_text(encoding="utf-8")
    assert CLIP_SHA in text


@needs_shell
def test_a_good_stick_verifies(tmp_path):
    code, out = run(make_stick(tmp_path, files=FULL_STICK), "-Step", "Verify")
    assert code == 0, out
    assert "The stick is complete" in out and out.count("OK      ") == len(FULL_STICK)
    assert not any(line.startswith("WARN") for line in out.splitlines()), out
    assert f"0 of {len(DEMO_USES)} demo files missing." in out


@needs_shell
@pytest.mark.parametrize("prefixes", [("models/genai/",), ("configs/", "data/")])
def test_verify_warns_for_each_missing_demo_file(tmp_path, prefixes):
    dropped = {rel for rel in FULL_STICK if rel.startswith(prefixes)}
    code, out = run(make_stick(tmp_path, files=FULL_STICK, drop=dropped), "-Step", "Verify")
    assert code == 0, out
    expected = sorted(f"WARN  missing {PureWindowsPath(rel)} ({use})"
                      for rel, use in DEMO_USES.items() if rel in dropped)
    assert sorted(line for line in out.splitlines() if line.startswith("WARN")) == expected, out
    assert out.splitlines()[-2:] == [f"{len(expected)} of {len(DEMO_USES)} demo files missing.", "Done."], out


@needs_shell
def test_a_present_demo_file_still_needs_the_recorded_hash(tmp_path):
    rel = "models/genai/Whisper-Small.hef"
    code, out = run(make_stick(tmp_path, files=FULL_STICK, wrong=(rel,)), "-Step", "Verify")
    assert code == 1 and "WRONG SHA-256" in out and "Whisper-Small.hef" in out


@needs_shell
def test_a_file_that_does_not_match_is_not_used(tmp_path):
    code, out = run(make_stick(tmp_path, wrong=("models/helmet_probe.npz",)), "-Step", "Verify")
    assert code == 1 and "WRONG SHA-256 models" in out and "helmet_probe.npz" in out


@needs_shell
def test_a_file_that_is_not_listed_is_not_used(tmp_path):
    code, out = run(make_stick(tmp_path, unlisted=("models/genai/qwen.hef",)), "-Step", "Verify")
    assert code == 1 and "NOT LISTED in SHA256SUMS.txt" in out


@needs_shell
def test_a_stick_without_the_asus_driver_zip_is_not_complete(tmp_path):
    code, out = run(make_stick(tmp_path, drop=("UGen300_driver.zip",)), "-Step", "Verify")
    assert code == 1 and "MISSING the ASUS driver .zip" in out


@needs_shell
def test_steps_can_be_given_together_the_way_powershell_file_passes_them(tmp_path):
    code, out = run(make_stick(tmp_path), "-Step", "Power,Verify", "-DryRun")
    assert code == 0, out
    assert "WOULD: mains power" in out and "The stick is complete" in out and "unknown step" not in out


@needs_shell
def test_a_missing_model_stops_it(tmp_path):
    code, out = run(make_stick(tmp_path, drop=("models/helmet_yolov8s.hef",)), "-Step", "Verify")
    assert code == 1 and "MISSING models" in out and "helmet_yolov8s.hef" in out


@needs_shell
def test_an_older_clip_file_with_the_same_name_is_refused_even_when_the_stick_lists_it(tmp_path):
    # the stick's own list agrees with the file, but it is not A4's rebuild: the pinned hash decides
    code, out = run(make_stick(tmp_path), "-Step", "Verify", clip=CLIP_SHA)
    assert code == 1 and "NOT THE PINNED FILE" in out and "clip_vit_b_32.hef" in out
    code, out = run(make_stick(tmp_path), "-Step", "Models", "-DryRun", clip=CLIP_SHA)
    assert code == 1 and "nothing was copied" in out and "WOULD: copy" not in out


@needs_shell
def test_models_dry_run_lists_the_copies_the_stop_and_start_and_changes_nothing(tmp_path):
    code, out = run(make_stick(tmp_path), "-Step", "Models", "-DryRun")
    assert code == 0, out
    assert out.count("WOULD: copy") == 4 and "WOULD: start the SayGuard service" in out and "WOULD: stop the SayGuard service" in out
    assert "genai" in out and "DO:" not in out


@needs_shell
def test_an_unknown_step_is_refused(tmp_path):
    code, out = run(make_stick(tmp_path), "-Step", "Everything")
    assert code == 1 and "unknown step" in out


# ---- C10 (#52 item 4): -Step Mode, the service runs a demo configuration ----
XML = (ROOT / "installer" / "sayguard-service.xml").read_text(encoding="utf-8")


def make_app(tmp_path):
    app = tmp_path / "app"
    (app / "configs").mkdir(parents=True)
    (app / "configs" / "product.yaml").write_text("product", encoding="ascii")
    (app / "sayguard-service.xml").write_text(XML, encoding="utf-8")
    return app


@needs_shell
def test_mode_without_a_mode_says_what_runs_now(tmp_path):
    stick, app = make_stick(tmp_path), make_app(tmp_path)
    code, out = run(stick, "-Step", "Mode", "-AppDir", str(app))
    assert code == 0 and "configs" in out and "product.yaml" in out


@needs_shell
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs an unprivileged user and POSIX permissions")
def test_mode_explains_how_to_retry_an_unreadable_service_xml(tmp_path):
    stick, app = make_stick(tmp_path), make_app(tmp_path)
    xml = app / "sayguard-service.xml"
    permissions = xml.stat().st_mode
    xml.chmod(0)
    try:
        code, out = run(stick, "-Step", "Mode", "-AppDir", str(app), "-DryRun")
    finally:
        xml.chmod(permissions)
    assert code == 1, out
    assert "Rerun this step in an administrator PowerShell." in out


@needs_shell
def test_mode_dry_run_checks_the_file_and_changes_nothing(tmp_path):
    stick, app = make_stick(tmp_path), make_app(tmp_path)
    code, out = run(stick, "-Step", "Mode", "-Mode", "demo", "-AppDir", str(app), "-DryRun")
    assert code == 0, out
    assert "OK      configs" in out and "demo.yaml" in out and "WOULD" in out
    assert (app / "sayguard-service.xml").read_text(encoding="utf-8") == XML           # the XML is as it was
    assert not (app / "configs" / "demo.yaml").exists() and not (app / "sayguard-service.xml.orig").exists()


@needs_shell
@pytest.mark.parametrize("how", ["missing", "wrong", "unlisted"])
def test_mode_refuses_a_config_that_is_missing_or_does_not_match_the_stick(tmp_path, how):
    rel = "configs/demo.yaml"
    stick = make_stick(tmp_path, drop=(rel,) if how == "missing" else (), wrong=(rel,) if how == "wrong" else (),
                       unlisted=(rel,) if how == "unlisted" else ())
    app = make_app(tmp_path)
    code, out = run(stick, "-Step", "Mode", "-Mode", "demo", "-AppDir", str(app), "-DryRun")
    assert code == 1 and "nothing was changed" in out
    assert (app / "sayguard-service.xml").read_text(encoding="utf-8") == XML


@needs_shell
def test_mode_needs_an_installed_sayguard(tmp_path):
    code, out = run(make_stick(tmp_path), "-Step", "Mode", "-Mode", "product", "-AppDir", str(tmp_path / "nothing"), "-DryRun")
    assert code == 1 and "run the SayGuard installer first" in out


def test_the_service_xml_still_has_the_argument_the_mode_step_changes():
    assert re.search(r'(--config\s+")%BASE%\\configs\\([^"\\]+)(")', XML)



@needs_shell
def test_models_no_longer_copies_the_warehouse_detector(tmp_path):
    stick = make_stick(tmp_path)
    (stick / "models" / "site_yolov8s_r544.hef").write_bytes(b"warehouse detector")      # left on an old stick: not needed any more
    code, out = run(stick, "-Step", "Models", "-DryRun")
    assert code == 0, out
    assert "copy models" in out and "site_yolov8s_r544.hef" not in out


@needs_shell
@pytest.mark.parametrize("mode", ["helmet", "warehouse"])
def test_the_two_old_modes_are_gone(tmp_path, mode):
    stick, app = make_stick(tmp_path), make_app(tmp_path)
    code, out = run(stick, "-Step", "Mode", "-Mode", mode, "-AppDir", str(app), "-DryRun")
    assert code != 0 and "WOULD" not in out and "Done." not in out, out
    assert (app / "sayguard-service.xml").read_text(encoding="utf-8") == XML


@needs_shell
def test_mode_given_without_the_mode_step_is_refused_and_changes_nothing(tmp_path):
    stick, app = make_stick(tmp_path), make_app(tmp_path)
    code, out = run(stick, "-Mode", "demo", "-AppDir", str(app), "-DryRun")
    assert code == 1 and "only works with -Step Mode" in out and "nothing was changed" in out
    assert (app / "sayguard-service.xml").read_text(encoding="utf-8") == XML


@needs_shell
def test_clean_refuses_while_the_service_does_not_run_the_demo_config(tmp_path):
    stick, app = make_stick(tmp_path), make_app(tmp_path)      # the installer's XML points at product.yaml
    code, out = run(stick, "-Step", "Clean", "-AppDir", str(app), "-DryRun")
    assert code == 1 and "Nothing was deleted" in out and "WOULD" not in out
    assert (app / "sayguard-service.xml").read_text(encoding="utf-8") == XML


@needs_shell
def test_clean_dry_run_on_the_demo_config_lists_and_deletes_nothing(tmp_path):
    stick, app = make_stick(tmp_path), make_app(tmp_path)
    xml = XML.replace("product.yaml", "demo.yaml")
    assert xml != XML
    (app / "sayguard-service.xml").write_text(xml, encoding="utf-8")
    old = app / "configs" / "demo_helmet.yaml"
    old.write_text("old mode", encoding="ascii")
    code, out = run(stick, "-Step", "Clean", "-AppDir", str(app), "-DryRun")
    assert code == 0, out
    assert "nothing was deleted: dry run" in out and f"WOULD: delete {old}" in out
    assert old.exists()


def _is_admin():
    try:
        import ctypes
        return os.name == "nt" and bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


@needs_shell
@pytest.mark.skipif(not _is_admin(), reason="the step needs an administrator PowerShell on Windows (ProgramData path)")
def test_clean_deletes_only_the_leftovers_of_the_old_modes(tmp_path, monkeypatch):
    pd = tmp_path / "pd"
    data = pd / "SayGuard"
    keep = [data / "models" / "helmet_yolov8s.hef", data / "models" / "genai" / "Qwen2.5-1.5B-Instruct.hef", data / "state-demo" / "local.yaml", data / "videos" / "site" / "Warehouse_010" / "Camera_0005.mp4"]
    gone = [data / "videos" / "streams" / "cam01.mp4", data / "videos" / "site" / "Warehouse_009" / "Camera_0000.mp4", data / "datasets" / "x" / "map.png", data / "models" / "site_yolov8s_r544.hef",
            data / "state-demo_helmet" / "rules.json", data / "state-demo_warehouse" / "rules.json"]
    for f in keep + gone:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x", encoding="ascii")
    stick, app = make_stick(tmp_path), make_app(tmp_path)
    (app / "sayguard-service.xml").write_text(XML.replace("product.yaml", "demo.yaml"), encoding="utf-8")
    for n in ("demo_helmet.yaml", "demo_warehouse.yaml", "demo.yaml"):
        (app / "configs" / n).write_text("x", encoding="ascii")
    monkeypatch.setenv("ProgramData", str(pd))
    code, out = run(stick, "-Step", "Clean", "-AppDir", str(app))
    assert code == 0, out
    assert all(f.exists() for f in keep) and not any(f.exists() for f in gone)
    assert (app / "configs" / "demo.yaml").exists() and (app / "configs" / "product.yaml").exists()
    assert not (app / "configs" / "demo_helmet.yaml").exists() and not (app / "configs" / "demo_warehouse.yaml").exists()
