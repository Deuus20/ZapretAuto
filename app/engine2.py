"""Flowseal 2.x (zapret2) engine files: verified download into data/engines/flowseal2.

Версия живёт отдельно от vendor/zapret, поэтому старый движок остаётся целым и включить его
обратно можно без переустановки. Архив проверяется по sha256 из GitHub asset digest."""
import re
import shutil
import zipfile
from pathlib import Path

from . import paths, updater


def base() -> Path:
    """Where 2.x lives. Not a module constant: data/ is replaced by tests and portable copies."""
    return paths.DATA / "engines" / "flowseal2"


def _ver_key(name: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in name.strip().lstrip("vV").split("."))
    except ValueError:
        return (0,)


def _installed_dirs() -> list[Path]:
    try:
        return [p for p in base().iterdir() if p.is_dir() and (p / "bin" / "winws2.exe").is_file()]
    except OSError:
        return []


def bundled() -> Path | None:
    """2.x, поставленная вместе с программой: работает без первого скачивания."""
    p = paths.VENDOR / "flowseal2"
    return p if (p / "bin" / "winws2.exe").is_file() else None


def _version_of(p: Path) -> str:
    try:
        return (p / "VERSION").read_text(encoding="utf-8").strip() or p.name
    except OSError:
        return p.name


def root() -> Path | None:
    """Установленная версия 2.x: сначала data/engines (обновления), потом встроенная в vendor."""
    dirs = _installed_dirs()
    return max(dirs, key=lambda p: _ver_key(p.name)) if dirs else bundled()


def version() -> str:
    r = root()
    return _version_of(r) if r is not None else ""


def installed() -> bool:
    return root() is not None


def _find_root(base: Path) -> Path | None:
    """Корень архива: папка, где рядом с winws2.exe лежат lua/ и general*.bat."""
    for exe in base.rglob("winws2.exe"):
        cand = exe.parent.parent
        if (cand / "lua").is_dir() and list(cand.glob("general*.bat")):
            return cand
    return None


def _validate(root: Path) -> None:
    if not (root / "bin" / "winws2.exe").is_file():
        raise RuntimeError("в архиве 2.0.0 нет bin/winws2.exe")
    if not list((root / "lua").glob("*.lua")):
        raise RuntimeError("в архиве 2.0.0 нет lua/*.lua")
    if not (root / "lists").is_dir():
        raise RuntimeError("в архиве 2.0.0 нет папки lists")
    if not list(root.glob("general*.bat")):
        raise RuntimeError("в архиве 2.0.0 нет general*.bat")


def install(log=print, tag: str | None = None) -> bool:
    """Скачать и поставить Flowseal 2.x. True, если версия уже стоит или установлена сейчас."""
    want = (tag or "").strip().lstrip("vV")
    rel_tag, url, digest = updater.latest_release()
    if not re.match(r"^2(\.\d+)+$", rel_tag.lstrip("vV")):
        raise RuntimeError(f"Flowseal {rel_tag} это не 2.x: новый движок не установлен")
    cur = root()
    if cur is not None and _version_of(cur) == rel_tag and (not want or _version_of(cur) == want):
        return True
    dest = base() / rel_tag
    if (dest / "bin" / "winws2.exe").is_file():
        return True
    if not digest:
        raise RuntimeError("у релиза 2.0.0 нет контрольной суммы, установка отменена")
    log(f"Flowseal {rel_tag}: скачиваю…")
    td = updater._stage("engine2_")
    try:
        zpath = td / "release.zip"
        updater._download(url, zpath)
        if updater._sha256(zpath) != digest:
            raise RuntimeError("контрольная сумма архива 2.0.0 не совпала")
        ex = td / "x"
        with zipfile.ZipFile(zpath) as z:
            updater._safe_extract(z, ex)
        found = _find_root(ex)
        if found is None:
            raise RuntimeError("в архиве 2.0.0 не найден корень с winws2.exe")
        _validate(found)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.move(str(found), str(tmp))
        (tmp / "VERSION").write_text(rel_tag, encoding="utf-8")
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        tmp.rename(dest)
        # 2.0.0 кладёт заглушку ipset-all.txt и настоящий список в .backup
        stub = dest / "lists" / "ipset-all.txt"
        backup = dest / "lists" / "ipset-all.txt.backup"
        if backup.is_file() and (not stub.exists() or stub.stat().st_size < backup.stat().st_size):
            shutil.copy2(backup, stub)
        from . import vendorcheck
        vendorcheck.write_manifest(dest)  # целостность 2.0.0: bin, lua, general*.bat, VERSION
    finally:
        shutil.rmtree(td, ignore_errors=True)
    log(f"Flowseal {rel_tag}: установлен")
    return True
