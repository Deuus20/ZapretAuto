"""Flowseal 2.x (zapret2) engine files: bundled in vendor and optional.

Версия живёт отдельно от vendor/zapret, поэтому старый движок остаётся целым и включить его
обратно можно без переустановки. Приложение больше не скачивает и не обновляет zapret."""
from pathlib import Path

from . import paths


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
    """Версия 2.x только из комплекта (vendor/zapret/flowseal2).

    Старые копии в data/engines больше не используются: они могли остаться от прежней установки 2.0.0
    неполными или устаревшими и подменяли встроенный движок. data/ - каталог пользовательских данных."""
    return bundled()


def version() -> str:
    r = root()
    return _version_of(r) if r is not None else ""


def installed() -> bool:
    return root() is not None
