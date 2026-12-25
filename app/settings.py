"""data/settings.json: thread-safe, atomic writes, tolerant reads, mtime-cached."""
import copy
import json
import os
import threading
import time

from . import paths
from .engine import STRATEGY_KEYS as ENGINE_KEYS

_lock = threading.RLock()
_cache: tuple[float, dict] | None = None
# a fresh install (no settings.json yet) starts with these: games are watched and their traffic goes through
# the bypass, the app comes up with Windows, full settings are shown. main.py calls first_run() at start.
FIRST_RUN = {"game_watch": True, "game_capture": True, "game_tcp": True, "game_udp": True, "autostart": True,
             "show_advanced": True, "engine": "zapret1", "engine_choice_made": True, "engine_default_1": True,
             "mix_flowseal2": True}
def _file():
    return paths.DATA / "settings.json"
def load_settings(strict: bool = False) -> dict:
    """strict: raise OSError when the file exists but can't be read (a save must not write over it)."""
    global _cache
    p = _file()
    with _lock:
        try:
            m = p.stat().st_mtime
        except OSError:
            return {}
        if _cache and _cache[0] == m:
            return copy.deepcopy(_cache[1])  # callers edit nested dicts (strategy, games)
        try:
            text = p.read_text(encoding="utf-8-sig")  # tolerate BOM (Notepad, PowerShell)
        except OSError:  # locked by an antivirus/editor for a moment: not corrupt, keep the file
            if strict:
                raise
            return {}
        try:
            d = json.loads(text)
            if not isinstance(d, dict):
                raise ValueError("not a dict")
        except ValueError:
            try:
                os.replace(p, p.with_suffix(".json.bad"))  # keep the broken file for inspection
            except OSError:
                pass
            return {}
        _cache = (m, d)
        return copy.deepcopy(d)
def _write(d: dict) -> None:
    """Write the whole dict; caller holds _lock. Used by save_settings and migration (which deletes keys)."""
    global _cache
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(d, indent=1, ensure_ascii=False, default=list))
        f.flush()
        os.fsync(f.fileno())  # a power cut right after the rename must not leave an empty file
    os.replace(tmp, p)
    _cache = None


def save_settings(**kw) -> None:
    global _cache
    with _lock:
        for attempt in range(5):  # a read error here would save only kw and lose every other setting
            try:
                d = load_settings(strict=True) | kw
                break
            except OSError:
                if attempt == 4:
                    raise
                time.sleep(0.2)
        _write(d)
def first_run() -> bool:
    """Write FIRST_RUN if there are no settings yet (fresh install). True if it did."""
    with _lock:
        if _file().exists():
            return False
        save_settings(**FIRST_RUN)
        return True


def migrate() -> None:
    """Привести старые настройки к выбору движка: strategy -> strategy_zapret1, убрать zapret2.

    У каждого движка свой последний выбор (`strategy_zapret1`, `strategy_flowseal2`) и свой «Авто»
    (`auto_choice_<engine>`). Пока движок активен, свежий выбор лежит в `strategy`, поэтому его копия
    обновляется здесь: иначе последний ручной выбор 2.0.0 терялся при возврате на 1.10.4."""
    with _lock:
        d = load_settings()
        if not d:
            return
        changed = False
        auto = d.pop("auto_choice", None)  # old builds stored one shared «Авто» for both engines
        if auto is not None:
            changed = True
        raw_engine = d.get("engine")
        active = raw_engine if isinstance(raw_engine, str) and raw_engine in ENGINE_KEYS else "zapret1"
        if isinstance(d.get("strategy"), dict) and d["strategy"] and d.get(ENGINE_KEYS[active]) != d["strategy"]:
            d[ENGINE_KEYS[active]] = d["strategy"]
            changed = True
        if not d.get("engine_default_1"):
            if d.get("engine") == "flowseal2":
                if "strategy" in d and "strategy_flowseal2" not in d:
                    d["strategy_flowseal2"] = d["strategy"]
                d["strategy"] = d.get("strategy_zapret1") or {}
            d["engine"] = "zapret1"  # 1.10.4 снова стандарт; 2.0.0 включается кнопкой
            d["engine_choice_made"] = True
            d["engine_default_1"] = True
            changed = True
        if not d.get("engine_choice_made"):
            if d.get("engine") == "flowseal2":
                if "strategy" in d and "strategy_flowseal2" not in d:
                    d["strategy_flowseal2"] = d["strategy"]
                d["strategy"] = d.get("strategy_zapret1") or {}
            else:
                if "strategy" in d and "strategy_zapret1" not in d:
                    d["strategy_zapret1"] = d["strategy"]
            d["engine"] = "zapret1"  # старый движок снова стандарт, 2.0.0 включается кнопкой
            d["engine_choice_made"] = True
            changed = True
        elif d.get("engine") not in ENGINE_KEYS:
            d["engine"] = "zapret1"
            changed = True
        if isinstance(auto, dict) and auto:
            # A single old «Авто» belongs to the engine whose saved strategy equals it; the active engine
            # wins ties. Per-engine value already present is newer: never overwrite it.
            owners = [e for e, key in ENGINE_KEYS.items() if d.get(key) == auto]
            eng = raw_engine if isinstance(raw_engine, str) and raw_engine in ENGINE_KEYS else "zapret1"
            raw_owner = d.get("last_pick_engine")
            if eng in owners:  # the active strategy is this auto pick: a crash before the GUI mirrored it
                owner = eng
            elif isinstance(raw_owner, str) and raw_owner in ENGINE_KEYS:
                owner = raw_owner
            elif owners:
                owner = owners[0]
            else:
                owner = eng
            key = f"auto_choice_{owner}"
            if not d.get(key):
                d[key] = auto
                changed = True
            if d.get("last_pick_engine") != owner:
                d["last_pick_engine"] = owner
                changed = True
        elif d.get("last_pick") and not d.get("last_pick_engine"):
            # A pick from before engine selection belongs to 1.x: 2.0.0 did not exist then.
            d["last_pick_engine"] = raw_engine if isinstance(raw_engine, str) and raw_engine in ENGINE_KEYS else "zapret1"
            changed = True
        if "strategy" in d and "strategy_zapret1" not in d:
            d["strategy_zapret1"] = d["strategy"]
            changed = True
        for dead in ("zapret2", "zapret2_auto", "networks", "net_asn", "share_never"):
            if dead in d:
                d.pop(dead)
                changed = True
        if changed:
            _write(d)
