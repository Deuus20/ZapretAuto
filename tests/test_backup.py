"""Резервная копия настроек и пресетов: zip, проверка путей и безопасность импорта."""
import json
import zipfile

import pytest

from app import backup, paths, settings

BAT = ('@echo off\r\n"%BIN%winws.exe" --wf-tcp=80,443 --wf-udp=443 '
       '--filter-tcp=80,443 --hostlist=%LISTS%list-general.txt\r\n')


def test_export_import_roundtrip(tmp_path):
    settings.save_settings(strategy={"base": "ALT8", "picks": {}}, auto_repick=False)
    (paths.PRESETS / "mix.bat").write_bytes(BAT.encode("utf-8"))
    (paths.PRESETS / "extra.bat").write_bytes(BAT.encode("utf-8"))
    archive = tmp_path / "backup.zip"
    info = backup.export_backup(archive)
    assert info["presets"] == 2 and archive.exists()
    with zipfile.ZipFile(archive) as z:
        names = set(z.namelist())
        assert {"manifest.json", "settings.json", "presets/mix.bat", "presets/extra.bat"} <= names
        assert isinstance(json.loads(z.read("settings.json")), dict)

    settings.save_settings(auto_repick=True)
    (paths.PRESETS / "mix.bat").write_bytes(BAT.replace("80,443", "1234").encode("utf-8"))
    backup.import_backup(archive)
    assert settings.load_settings()["auto_repick"] is False
    assert (paths.PRESETS / "mix.bat").read_bytes() == BAT.encode("utf-8")
    assert (paths.DATA / "import-backup" / "settings.json").exists()
    assert (paths.DATA / "import-backup" / "mix.bat").exists()


def test_import_rejects_path_traversal_and_leaves_settings(tmp_path):
    settings.save_settings(auto_repick=False)
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("manifest.json", json.dumps({"app": "ZapretAuto", "format": 1}))
        z.writestr("settings.json", "{}")
        z.writestr("../evil.bat", BAT)
    with pytest.raises(ValueError, match="подозрительный"):
        backup.import_backup(bad)
    assert settings.load_settings()["auto_repick"] is False
    assert not (paths.DATA / "evil.bat").exists()


def test_import_rejects_unsafe_preset_before_writing(tmp_path):
    settings.save_settings(auto_repick=False)
    bad = tmp_path / "bad.zip"
    bad_bat = BAT.replace("--hostlist=%LISTS%list-general.txt",
                          "--hostlist=%LISTS%list-general.txt --pidfile=@p.txt")
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("manifest.json", json.dumps({"app": "ZapretAuto", "format": 1}))
        z.writestr("settings.json", json.dumps({"auto_repick": True}))
        z.writestr("presets/bad.bat", bad_bat)
    with pytest.raises(ValueError, match="запрещённая опция"):
        backup.import_backup(bad)
    assert settings.load_settings()["auto_repick"] is False
    assert not (paths.PRESETS / "bad.bat").exists()


def test_import_rejects_a_file_that_is_not_a_backup(tmp_path):
    bad = tmp_path / "x.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("manifest.json", json.dumps({"app": "Other", "format": 1}))
        z.writestr("settings.json", "{}")
    with pytest.raises(ValueError, match="не резервная копия"):
        backup.import_backup(bad)
