"""Which bypass engine is active: Flowseal 1.x (winws.exe) or Flowseal 2.x (winws2.exe + Lua).

Один движок работает одновременно. Старый живёт в vendor/zapret и не меняется, новый ставится
отдельно в data/engines/flowseal2, поэтому вернуться на старый можно без переустановки."""
from dataclasses import dataclass
from pathlib import Path

from . import paths

ZAPRET1 = "zapret1"
FLOWSEAL2 = "flowseal2"
ENGINES = (ZAPRET1, FLOWSEAL2)

TITLES = {ZAPRET1: "Flowseal 1.10.4", FLOWSEAL2: "Flowseal 2.0.0"}
SHORT = {ZAPRET1: "1.10.4", FLOWSEAL2: "2.0.0"}
STRATEGY_KEYS = {ZAPRET1: "strategy_zapret1", FLOWSEAL2: "strategy_flowseal2"}


@dataclass(frozen=True)
class EngineInfo:
    id: str
    title: str
    exe: str

    @property
    def installed(self) -> bool:
        return installed(self.id)

    @property
    def version(self) -> str:
        return version(self.id)


def normalize(engine: str | None) -> str:
    """Unknown or missing setting means the old engine: it is the one that is always installed."""
    return engine if engine in ENGINES else ZAPRET1


def title(engine: str | None) -> str:
    return TITLES[normalize(engine)]


def info(engine: str | None) -> EngineInfo:
    engine = normalize(engine)
    return EngineInfo(engine, TITLES[engine], "winws.exe" if engine == ZAPRET1 else "winws2.exe")


def strategies_for(engine: str | None):
    """Strategies of the selected engine; a missing engine2 returns an empty list, not an exception."""
    engine = normalize(engine)
    if engine == FLOWSEAL2:
        from . import strategies2
        return strategies2.load_all()
    from . import strategies
    return strategies.load_all()


def version(engine: str | None) -> str:
    engine = normalize(engine)
    if engine == FLOWSEAL2:
        from . import engine2
        return engine2.version() or "не установлен"
    from . import updater
    return updater.current_version()


def installed(engine: str | None) -> bool:
    engine = normalize(engine)
    if engine == FLOWSEAL2:
        from . import engine2
        return engine2.installed()
    return (paths.BIN / "winws.exe").is_file()


def targets_file(engine: str | None) -> Path | None:
    """targets.txt of the engine, or None when the engine is not installed."""
    engine = normalize(engine)
    if engine == FLOWSEAL2:
        from . import engine2
        root = engine2.root()
        f = root / "utils" / "targets.txt" if root else None
        return f if f and f.is_file() else None
    f = paths.VENDOR / "utils" / "targets.txt"
    return f if f.is_file() else None


def runner(engine: str | None):
    from .runner import Runner
    return Runner(normalize(engine))
