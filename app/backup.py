"""Резервная копия настроек и своих пресетов в zip: экспорт и импорт без исполнения файлов."""
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

from . import __version__, paths, settings, strategies

MANIFEST = "manifest.json"
SETTINGS = "settings.json"
FORMAT = 1
MAX_ZIP_BYTES = 16 * 1024 * 1024
MAX_SETTINGS_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_PRESETS = 200
_PRESET_NAME = re.compile(r"[^<>:\"/\\|?*\x00-\x1f]+\.bat")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
             *(f"lpt{i}" for i in range(1, 10))}


def _safe_preset_name(entry: str) -> str | None:
    """Имя .bat внутри presets/: только простой файл без путей, устройств и системных имён Windows."""
    if not entry.startswith("presets/"):
        return None
    name = entry[len("presets/"):]
    if "/" in name or "\\" in name or not _PRESET_NAME.fullmatch(name):
        return None
    if name.rsplit(".", 1)[0].lower() in _RESERVED or name.lower().startswith(("con.", "prn.", "aux.", "nul.")):
        return None
    return name


def export_backup(path: str | Path) -> dict:
    """Настройки и data/presets/*.bat в один zip; ничего не исполняет и не меняет."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = settings.load_settings()
    presets = sorted(p for p in (paths.PRESETS.glob("*.bat") if paths.PRESETS.exists() else ()) if p.is_file())
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(MANIFEST, json.dumps({"app": "ZapretAuto", "format": FORMAT,
                                             "version": __version__, "created": time.time()},
                                            ensure_ascii=False, indent=1))
            z.writestr(SETTINGS, json.dumps(data, ensure_ascii=False, indent=1))
            for p in presets:
                z.write(p, "presets/" + p.name)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return {"settings": bool(data), "presets": len(presets), "path": str(dest)}


def _validate_preset(raw: bytes, name: str) -> None:
    if len(raw) > strategies.PRESET_MAX_BYTES:
        raise ValueError(f"пресет {name} больше {strategies.PRESET_MAX_BYTES} байт")
    if "winws.exe" not in raw.decode("utf-8", errors="replace"):
        raise ValueError(f"в файле {name} нет команды winws.exe")
    with tempfile.TemporaryDirectory(prefix="zapretauto-import-") as td:
        p = Path(td) / name
        p.write_bytes(raw)
        s = strategies.parse_bat(p)
        if not s.profiles or not any(a.startswith("--filter-") for pr in s.profiles for a in pr.args):
            raise ValueError(f"в пресете {name} нет профиля с --filter-")
        s.untrusted = True  # импортированный файл лежит в data/presets: проверяем как чужой
        s.argv()


def import_backup(path: str | Path) -> dict:
    """Проверить и импортировать настройки и пресеты. Сначала проверяется весь архив, потом
    делается копия текущих файлов, и только затем идёт запись; zip-пути и устройства запрещены."""
    src = Path(path)
    if not src.is_file():
        raise ValueError("файл резервной копии не найден")
    if src.stat().st_size > MAX_ZIP_BYTES:
        raise ValueError("архив больше 16 МБ")
    try:
        with zipfile.ZipFile(src) as z:
            infos = z.infolist()
            seen: set[str] = set()
            total = 0
            entries: dict[str, zipfile.ZipInfo] = {}
            for info in infos:
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/") or name in seen:
                    raise ValueError(f"подозрительный путь в архиве: {info.filename}")
                seen.add(name)
                total += info.file_size
                if total > MAX_TOTAL_BYTES:
                    raise ValueError("распакованный архив больше 16 МБ")
                if name == MANIFEST:
                    if info.file_size > 64 * 1024:
                        raise ValueError("манифест архива слишком большой")
                elif name == SETTINGS:
                    if info.file_size > MAX_SETTINGS_BYTES:
                        raise ValueError("settings.json в архиве слишком большой")
                elif _safe_preset_name(name) is not None:
                    if info.file_size > strategies.PRESET_MAX_BYTES:
                        raise ValueError(f"пресет {name} слишком большой")
                else:
                    raise ValueError(f"лишний файл в архиве: {info.filename[:80]}")
                entries[name] = info
            if MANIFEST not in entries or SETTINGS not in entries:
                raise ValueError("в архиве нет manifest.json или settings.json")
            try:
                man = json.loads(z.read(entries[MANIFEST]))
            except (ValueError, UnicodeDecodeError) as e:
                raise ValueError("manifest.json не читается") from e
            if not isinstance(man, dict) or man.get("app") != "ZapretAuto" or man.get("format") != FORMAT:
                raise ValueError("это не резервная копия ZapretAuto")
            try:
                data = json.loads(z.read(entries[SETTINGS]))
            except (ValueError, UnicodeDecodeError) as e:
                raise ValueError("settings.json не читается") from e
            if not isinstance(data, dict):
                raise ValueError("settings.json должен быть объектом")
            presets = []
            for name in sorted(n for n in entries if _safe_preset_name(n) is not None):
                if len(presets) >= MAX_PRESETS:
                    raise ValueError("в архиве слишком много пресетов")
                raw = z.read(entries[name])
                _validate_preset(raw, _safe_preset_name(name) or "preset.bat")
                presets.append((_safe_preset_name(name) or "preset.bat", raw))
    except zipfile.BadZipFile as e:
        raise ValueError("файл не является zip-архивом") from e
    # Всё проверено. Текущие файлы сохраняем в data/import-backup, чтобы импорт можно было откатить.
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_dir = paths.DATA / "import-backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    old_settings = paths.DATA / SETTINGS
    if old_settings.exists():
        shutil.copy2(old_settings, backup_dir / "settings.json")
    paths.PRESETS.mkdir(parents=True, exist_ok=True)
    for name, _raw in presets:
        old = paths.PRESETS / name
        if old.exists():
            shutil.copy2(old, backup_dir / name)
    for name, raw in presets:
        dst = paths.PRESETS / name
        tmp = dst.with_name(dst.name + ".tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, dst)
    settings.replace_settings(data)
    return {"settings": bool(data), "presets": len(presets), "backup": str(backup_dir),
            "created": str(stamp)}
