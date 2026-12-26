"""Лицензии и уведомления о сторонних компонентах должны ехать вместе с поставкой."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REQUIRED = [
    "LICENSE",
    "THIRD-PARTY-NOTICES.md",
    "LICENSES/INSTALLER-NOTICE.txt",
    "LICENSES/LGPL-3.0.txt",
    "LICENSES/GPL-3.0.txt",
    "LICENSES/GPL-2.0.txt",
    "LICENSES/MIT-zapret.txt",
    "LICENSES/MIT-flowseal.txt",
    "LICENSES/WinDivert-LICENSE.txt",
    "LICENSES/PSF-2.0.txt",
    "LICENSES/Apache-2.0-requests.txt",
    "LICENSES/NOTICE-requests.txt",
    "LICENSES/MIT-urllib3.txt",
    "LICENSES/BSD-3-Clause-psutil.txt",
]


def test_license_files_exist() -> None:
    missing = [p for p in REQUIRED if not (ROOT / p).is_file()]
    assert not missing, f"нет файлов лицензий: {missing}"


def test_mit_license_names_author() -> None:
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in text
    assert "Deusu20" in text


def test_third_party_notices_cover_bundled_components() -> None:
    text = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
    names = (
        "zapret",
        "Flowseal",
        "WinDivert",
        "winws2",
        "Lua",
        "Qt",
        "PySide6",
        "Cygwin",
        "Python",
        "PyInstaller",
        "curl_cffi",
        "requests",
        "urllib3",
        "psutil",
    )
    for name in names:
        assert name in text, name


def test_notices_versions_match_bundle() -> None:
    from app import __version__

    text = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
    assert f"| ZapretAuto | {__version__} |" in text
    for rel in ("vendor/zapret/VERSION", "vendor/zapret/flowseal2/VERSION"):
        version = (ROOT / rel).read_text(encoding="utf-8").strip()
        assert f"| Flowseal {version}" in text, f"{rel}: {version}"


def test_runtime_packages_versions_match_lock() -> None:
    pins = {}
    for line in (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9_.-]+)==([^\s\\]+)", line.strip())
        if match:
            pins[match.group(1).lower()] = match.group(2)
    text = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
    for name in ("psutil", "requests", "urllib3"):
        assert f"| {name} | {pins[name]} |" in text, f"{name}=={pins[name]} не указан в notices"


def test_referenced_license_files_exist() -> None:
    text = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
    refs = set(re.findall(r"LICENSES/[A-Za-z0-9._-]+", text))
    assert refs, "в notices нет ссылок на LICENSES/"
    missing = sorted(ref for ref in refs if not (ROOT / ref).is_file())
    assert not missing, f"нет файлов лицензий: {missing}"


def test_installer_shows_license() -> None:
    iss = (ROOT / "installer.iss").read_text(encoding="utf-8")
    assert "LicenseFile=LICENSES\\INSTALLER-NOTICE.txt" in iss


def test_build_copies_licenses_into_dist() -> None:
    build = (ROOT / "build.ps1").read_text(encoding="utf-8")
    assert "Copy-Item LICENSES\\* dist\\ZapretAuto\\LICENSES" in build
    assert "THIRD-PARTY-NOTICES.md" in build
