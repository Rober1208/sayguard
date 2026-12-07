"""C11 (#57): the licence list that ships with the installer.

installer/THIRD_PARTY_NOTICES.txt is written by hand.  These checks keep it aligned with what the installer is built from:
every package we ask for is named, the versions pinned in build.ps1 and fetch_winsw.ps1 are the ones the text says,
the installer shows the AGPL text and installs both files.  (build.ps1 itself compares the notices with the packages
that pip really installed; that needs a build and is not run here.)
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTICES_BYTES = (ROOT / "installer" / "THIRD_PARTY_NOTICES.txt").read_bytes()
NOTICES = NOTICES_BYTES.decode("ascii")
BUILD = (ROOT / "installer" / "build.ps1").read_text(encoding="ascii")
ISS = (ROOT / "installer" / "sayguard.iss").read_text(encoding="utf-8")
WINSW = (ROOT / "installer" / "fetch_winsw.ps1").read_text(encoding="ascii")
REQS = (ROOT / "installer" / "requirements-product.txt").read_text(encoding="ascii")
LICENSES = (ROOT / "docs" / "LICENSES.md").read_text(encoding="utf-8")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def listed_packages() -> dict[str, str]:
    """Section 2 of the notices: package -> licence text."""
    body = NOTICES.split("2. Python packages inside the bundled Python", 1)[1].split("\n3. ", 1)[0]
    out = {}
    for m in re.finditer(r"^    ([a-z0-9-]+) (\d[\w.]*)\s{2,}(.+)$", body, re.M):
        out[m.group(1)] = m.group(3).strip()
    return out


def test_every_package_we_ask_for_is_listed_with_a_licence():
    asked = [norm(re.split(r"[<>=!~ ]", ln.strip(), maxsplit=1)[0]) for ln in REQS.splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    assert len(asked) >= 10
    listed = listed_packages()
    assert len(listed) >= 27, "the package list in section 2 shrank"
    for name in asked:
        assert name in listed, f"{name} is installed but missing from THIRD_PARTY_NOTICES.txt"
    assert all(lic for lic in listed.values())


def test_the_pinned_versions_in_the_build_are_the_ones_the_notices_name():
    py = re.search(r"python-(\d+\.\d+\.\d+)-embed-amd64\.zip", BUILD).group(1)
    assert f"Python {py} " in NOTICES
    ff_name = re.search(r"\$FfmpegName = '(ffmpeg-n[\d.]+)-\d+-g([0-9a-f]+)-win64-lgpl", BUILD)
    version, commit = ff_name.group(1).removeprefix("ffmpeg-n"), ff_name.group(2)
    assert f"FFmpeg n{version}" in NOTICES and f"commit {commit}" in NOTICES
    assert "win64-lgpl" in BUILD and "LGPL-3.0" in NOTICES                      # the build is the LGPL one
    winsw = re.search(r"\$Version = '([\d.]+)'", WINSW).group(1)
    assert f"WinSW {winsw} " in NOTICES
    assert re.search(r"opencv-python-headless \d", NOTICES)


def test_ffmpeg_row_does_not_promise_anything_about_patents():
    # the old wording claimed the licence took care of patent disputes; the LGPL does not
    assert "does not settle any" in NOTICES and "patent" in NOTICES
    assert not re.search(r"(no|free of|without)\s+patent", NOTICES, re.I)
    assert "does not settle patents" in LICENSES


def test_hailo_parts_are_listed_as_not_carried_and_not_as_mit():
    sec3 = NOTICES.split("3. Installed by the vendor's own installer", 1)[1].split("4. Models and code", 1)[0]
    for word in ("HailoRT 5.3.2", "hailo-ollama", "GenAI", "hailo_firmware_eula", "neither contains nor copies"):
        assert word in sec3, word
    hailort_lines = [ln for ln in (sec3 + LICENSES).splitlines() if "HailoRT" in ln and "MIT" in ln]
    assert not [ln for ln in hailort_lines if re.search(r"HailoRT[^|]*\|\s*MIT", ln)]
    # Qwen2.5's attribution is in the notices (Apache-2.0)
    assert "Qwen2.5-1.5B-Instruct  - Apache-2.0" in NOTICES and "Alibaba Cloud" in NOTICES
    assert "mediamtx (MIT)" in NOTICES


def test_the_installer_shows_the_agpl_and_installs_the_notices():
    assert re.search(r"^LicenseFile=\.\.\\LICENSE\s*$", ISS, re.M)
    assert (ROOT / "LICENSE").read_text(encoding="ascii").lstrip().startswith("GNU AFFERO GENERAL PUBLIC LICENSE")
    assert "(Join-Path $root 'LICENSE')" in BUILD and "THIRD_PARTY_NOTICES.txt" in BUILD
    # the stage is copied whole into the program folder
    assert re.search(r'Source: "\{#StageDir\}\\\*"; DestDir: "\{app\}"', ISS)


def test_the_build_stops_when_a_package_is_not_in_the_notices():
    assert "does not list:" in BUILD and "THIRD_PARTY_NOTICES.txt" in BUILD
    # the check sits before anything is copied to the stage, right after pip
    assert BUILD.index("does not list:") < BUILD.index("# 3. the program")


def test_the_notices_file_is_plain_ascii_without_secrets():
    assert all(b < 128 for b in NOTICES_BYTES)
    assert not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", NOTICES.replace("5.1.0.95", ""))   # no IP address
    assert not re.search(r"[A-Za-z]:[\\/]+Users[\\/]", NOTICES, re.I)      # no user folder of any computer
