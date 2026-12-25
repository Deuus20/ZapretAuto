"""Flowseal 2.x (zapret2) engine files: bundled in vendor and optional.

Версия живёт отдельно от vendor/zapret, поэтому старый движок остаётся целым и включить его
обратно можно без переустановки. Приложение больше не скачивает и не обновляет zapret."""
from pathlib import Path

from . import paths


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
    """2.x, поставленная вместе с программой."""
    p = paths.VENDOR / "flowseal2"
    return p if (p / "bin" / "winws2.exe").is_file() else None


def _version_of(p: Path) -> str:
    try:
        return (p / "VERSION").read_text(encoding="utf-8").strip() or p.name
    except OSError:
        return p.name


def root() -> Path | None:
    """Версия 2.x: сначала data/engines, потом встроенная в vendor."""
    dirs = _installed_dirs()
    return max(dirs, key=lambda p: _ver_key(p.name)) if dirs else bundled()


def version() -> str:
    r = root()
    return _version_of(r) if r is not None else ""


def installed() -> bool:
    return root() is not None
