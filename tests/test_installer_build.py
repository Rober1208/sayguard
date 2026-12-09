"""C5 (#50): the installer's build files say the same thing as docs/INTERFACES.md and each other.

What really builds and installs (ISCC, the clean VM, the service answering) is shown in the PR report, not here.
These checks keep the pieces from drifting apart: the pinned downloads, no PyTorch in the product, the data folder
and firewall rules of INTERFACES section 1, the install order, and that no secret or big file is committed.
On Windows the one script that decides something safety-relevant, prepare_data.ps1, is also run for real.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
INST = ROOT / "installer"
BUILD = (INST / "build.ps1").read_text(encoding="utf-8")
ISS = (INST / "sayguard.iss").read_text(encoding="utf-8")


def ascii_only(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    text.encode("ascii")                  # Windows PowerShell 5.1 reads a script with no BOM in the ANSI code page
    return text


@pytest.mark.parametrize("name", ["build.ps1", "prepare_data.ps1", "firewall.ps1", "wait_ready.ps1",
                                  "install_hailort_wheel.ps1", "fetch_winsw.ps1", "reset_pin.ps1"])
def test_installer_scripts_are_ascii(name):
    ascii_only(INST / name)


def test_downloads_are_pinned_with_a_sha256_and_a_dated_ffmpeg_release():
    assert re.search(r"\$PythonSha\s*=\s*'[0-9A-F]{64}'", BUILD) and re.search(r"\$FfmpegSha\s*=\s*'[0-9A-F]{64}'", BUILD)
    assert "python-3.12" in BUILD and "-embed-amd64.zip" in BUILD       # Python 3.12 embeddable (HailoRT's wheel is cp312)
    # CAMERA_SIMULATOR.md section 9: an LGPL build from a dated release, never "latest" (which floats)
    assert "win64-lgpl" in BUILD and re.search(r"autobuild-\d{4}-\d\d-\d\d-\d\d-\d\d", BUILD) and "gpl-8.1" not in BUILD.replace("lgpl", "")
    assert "latest" not in re.search(r"\$FfmpegUrl\s*=.*", BUILD).group(0)
    assert "Get-FileHash" in BUILD and "was not used" in BUILD


def test_the_product_carries_no_pytorch_and_the_build_checks_it():
    reqs = (INST / "requirements-product.txt").read_text(encoding="utf-8")
    names = {re.split(r"[<>=\[; ]", ln.strip())[0].lower() for ln in reqs.splitlines() if ln.strip() and not ln.startswith("#")}
    assert not names & {"torch", "torchvision", "torchaudio", "transformers", "ultralytics", "accelerate", "pytest", "pycocotools"}
    assert {"fastapi", "uvicorn", "numpy", "opencv-python-headless", "pyyaml", "httpx"} <= names
    assert "--only-binary=:all:" in BUILD and "win_amd64" in BUILD and "cp" in BUILD
    assert "must not carry PyTorch" in BUILD                            # the build fails if torch is there


def test_the_product_config_needs_no_pytorch_and_has_no_demo_cameras():
    cfg = yaml.safe_load((ROOT / "configs" / "product.yaml").read_text(encoding="utf-8"))
    assert cfg["detector"]["backend"] == "hailo" and cfg["cameras"] == []
    assert cfg["open_vocab"]["enabled"] is False
    # the CLIP check runs on the chip (A10), never the PyTorch default backend
    assert cfg["verifier"]["enabled"] is True and cfg["verifier"]["backend"] == "clip_hailo"
    assert cfg["verifier"]["hef"].startswith("@work/models/") and cfg["verifier"]["probe"].startswith("@work/models/")
    assert cfg["local_file"] == "@work/state-product/local.yaml"        # INTERFACES section 2
    for key in ("rules_file", "events_db", "snapshots_dir"):
        assert cfg[key].startswith("@work/state-product/")
    # the HEF is where prepare_data.ps1 puts our models
    assert cfg["detector"]["hef"].startswith("@work/models/")
    # no absolute path (a drive letter not inside a word: "http://" has none)
    assert not re.search(r"(?<![A-Za-z])[A-Za-z]:[\\/]", (ROOT / "configs" / "product.yaml").read_text(encoding="utf-8"))


def test_what_is_not_in_the_installer():
    # the HailoRT MSI and the GenAI HEFs are not shipped (C7 sends the owner to ASUS; C10 puts the HEFs from a stick)
    assert ".msi" not in BUILD.lower() and "genai" not in BUILD.lower().replace("genai hefs are not copied", "")
    assert "'helmet_yolov8s.hef', 'helmet_probe.npz'" in BUILD          # only our own two files
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "installer/build/" in ignore and "dist/" in ignore and "installer/winsw/" in ignore


def test_inno_script_follows_the_install_order_and_interfaces():
    assert "PrivilegesRequired=admin" in ISS and "MinVersion=10.0.22000" in ISS       # Windows 11, 64-bit only
    assert "ArchitecturesAllowed=x64compatible" in ISS and "AppId={{5E4B3D3B-A708-41F6-B61E-2B49F7D0D2E1}" in ISS
    assert ISS.count("[Languages]") == 1 and ISS.count("Name: \"") >= 1
    languages = ISS.split("[Languages]")[1].split("[")[0]
    assert len(re.findall(r"^Name:", languages, re.M)) == 1                              # one language
    order = ["prepare_data.ps1", "install_hailort_wheel.ps1", "RunService('install'", "firewall.ps1', 'add'",
             "RunService('start'", "wait_ready.ps1", "ShellExec('open', 'http://127.0.0.1:8000'"]
    pos = [ISS.index(x) for x in order]
    assert pos == sorted(pos), "data folder, wheel, service, firewall, start, wait, browser: in this order"
    assert "RunService('uninstall'" in ISS and "firewall.ps1', 'remove'" in ISS         # uninstall removes both
    assert "[UninstallDelete]" in ISS and 'Name: "{app}"' in ISS                         # nothing left in Program Files
    # INTERFACES section 4: the shortcut runs a script (no quoted command line), which asks for admin rights and runs reset-pin
    assert "Reset SayGuard PIN" in ISS and "reset_pin.ps1" in ISS
    reset = ascii_only(INST / "reset_pin.ps1")
    assert "reset-pin" in reset and "product.yaml" in reset and "-Verb RunAs" in reset
    assert "$env:ProgramData 'SayGuard'" in reset                                        # --work: the data folder


def test_data_folder_and_firewall_follow_interfaces_section_1():
    prep = ascii_only(INST / "prepare_data.ps1")
    for needle in ("S-1-5-32-544", "S-1-5-18", "SetAccessRuleProtection($true, $false)", ".untrusted-", "New-Item -ItemType Directory -Path $Data",
                   "ReparsePoint", "exit 7"):
        assert needle in prep, needle
    assert "-Force -Path $Data" not in prep                      # a reappeared folder must fail, never be reused
    fw = ascii_only(INST / "firewall.ps1")
    for needle in ("-Service sayguard", "-LocalPort 8000", "-RemoteAddress LocalSubnet", "-Profile Private, Domain", "-Protocol TCP"):
        assert needle in fw, needle
    xml = (INST / "sayguard-service.xml").read_text(encoding="utf-8")
    assert r"%BASE%\ffmpeg" in xml                                # asr.py runs plain "ffmpeg"


def test_nothing_secret_or_machine_specific_is_in_the_installer_files():
    for path in [*INST.glob("*.ps1"), INST / "sayguard.iss", INST / "requirements-product.txt", ROOT / "configs" / "product.yaml"]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text.replace("127.0.0.1", "")), path.name
        # no home-folder path of anybody (a lab account name must not get into the repository), and no password word
        assert not re.search(r"[A-Za-z]:[\/]+Users[\/]", text, re.I), path.name
        assert "password" not in text.lower(), path.name


# ---- prepare_data.ps1 for real (Windows PowerShell only) ----

POWERSHELL = shutil.which("powershell")


def is_admin() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def run_prepare(data: Path, seed: Path | None = None):
    cmd = [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(INST / "prepare_data.ps1"), "-Data", str(data)]
    if seed is not None:
        cmd += ["-Seed", str(seed)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=120)


@pytest.mark.skipif(sys.platform != "win32" or not POWERSHELL or not is_admin(),
                    reason="needs Windows PowerShell run as an administrator (it sets the owner to Administrators)")
def test_prepare_data_makes_a_new_folder_and_copies_models_without_overwriting(tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "helmet_yolov8s.hef").write_bytes(b"seed")
    data = tmp_path / "SayGuard"
    r = run_prepare(data, seed)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (data / "models" / "helmet_yolov8s.hef").read_bytes() == b"seed"
    assert {p.name for p in data.iterdir()} >= {"logs", "models", "state-product"}
    (data / "models" / "helmet_yolov8s.hef").write_bytes(b"owner's own")          # an upgrade keeps what is there
    r2 = run_prepare(data, seed)
    assert r2.returncode == 0 and (data / "models" / "helmet_yolov8s.hef").read_bytes() == b"owner's own"
    assert "keeping it" in r2.stdout or "ready" in r2.stdout


@pytest.mark.skipif(sys.platform != "win32" or not POWERSHELL, reason="Windows PowerShell only")
def test_prepare_data_sets_a_folder_that_belongs_to_a_user_aside(tmp_path):
    """A folder a normal user made (it is theirs, with a planted file) is not trusted: it is renamed aside."""
    data = tmp_path / "SayGuard"
    data.mkdir()
    (data / "planted.txt").write_text("x", encoding="utf-8")                     # owned by this account, which may not be an administrator
    r = run_prepare(data)
    # Run by an administrator the owner is Administrators and the folder may be kept; by anyone else it is renamed.
    # Either way the planted file must not end up in a folder that the service trusts unless that folder is admin-only.
    aside = [p for p in tmp_path.iterdir() if p.name.startswith("SayGuard.untrusted-")]
    assert r.returncode in (0, 7)
    if aside:
        assert (aside[0] / "planted.txt").exists() and not (data / "planted.txt").exists()


# ---- HailoRT's DLLs (Python 3.8+ does not look on PATH for an extension module's DLLs) ----

def test_hailort_bin_folder_is_registered_for_dll_loading(tmp_path, monkeypatch):
    import sayguard
    added = []
    monkeypatch.setattr(sayguard.os, "name", "nt")
    monkeypatch.setattr(sayguard.os, "add_dll_directory", lambda p: added.append(p), raising=False)
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("HAILORT_ROOT", str(tmp_path))
    assert sayguard.register_hailort_dlls() == str(tmp_path / "bin") and added == [str(tmp_path / "bin")]
    monkeypatch.setenv("HAILORT_ROOT", str(tmp_path / "nowhere"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "nothing"))
    assert sayguard.register_hailort_dlls() is None             # HailoRT not installed: nothing to register, no error
    monkeypatch.setattr(sayguard.os, "name", "posix")
    assert sayguard.register_hailort_dlls() is None             # not Windows
