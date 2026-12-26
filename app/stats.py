"""Small event history (data/stats.json) for the Statistics tab. Keeps 30 days."""
import json
import math
import os
import threading
import time

from . import paths

_lock = threading.Lock()
KEEP = 30 * 86400
def _file():
    return paths.DATA / "stats.json"
def _load(strict: bool = False) -> list:
    try:
        text = _file().read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except UnicodeDecodeError:
        return []
    except OSError:
        if strict:
            raise
        return []
    try:
        d = json.loads(text)
    except (ValueError, TypeError):
        return []
    if not isinstance(d, list):
        return []
    # The file is not ours alone: it may be edited by hand or damaged by a tool. A valid JSON list of
    # something other than events (null, numbers, {"t": "x"}) must not crash startup or the statistics tab.
    out = []
    for e in d:
        if not isinstance(e, dict):
            continue
        t = e.get("t")
        if isinstance(t, bool) or not isinstance(t, (int, float)):
            continue
        if isinstance(t, float) and not math.isfinite(t):  # NaN/Infinity are valid JSON for Python's parser
            continue
        if not 0 <= t <= 4102444800:  # year 2100: a broken timestamp must not overflow localtime/uptime math
            continue
        if not isinstance(e.get("k"), str):
            continue
        out.append(e)
    return out
def record(kind: str, **data) -> None:
    """kind: check (ok: bool) | repick (reason) | crash | start | stop | ipset | switch (to)."""
    with _lock:  # history is a nice-to-have: a locked file must neither wipe it nor break the caller (crash restart)
        try:
            ev = [e for e in _load(strict=True) if e.get("t", 0) > time.time() - KEEP]
            ev.append({"t": time.time(), "k": kind, **data})
            f = _file()
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(ev), encoding="utf-8")
            os.replace(tmp, f)
        except OSError:
            pass
def summary(days: int = 7) -> dict:
    since = time.time() - days * 86400
    all_ev = sorted(_load(), key=lambda e: e.get("t", 0))
    ev = [e for e in all_ev if e.get("t", 0) > since]
    checks = [e for e in ev if e["k"] == "check"]
    ok = sum(1 for e in checks if e.get("ok"))
    # bypass uptime: sum of start->stop intervals (open interval counts until now)
    # Uptime counts the part of the interval inside the requested window: a bypass running for weeks
    # has its "start" older than `since`, and summing only events from the window would report 0 hours.
    intervals: list[tuple[float, float]] = []
    started, last = None, 0.0
    for e in all_ev:
        if e["k"] == "start":
            if started is not None:  # no "stop" (killed, power cut): ended by the last event
                intervals.append((started, last))
            started = e["t"]
        elif e["k"] in ("stop", "crash") and started is not None:
            intervals.append((started, e["t"]))
            started = None
        last = e["t"]
    if started is not None:
        intervals.append((started, time.time()))
    now = time.time()
    up = sum(max(0.0, min(b, now) - max(a, since)) for a, b in intervals)
    repicks = [e for e in ev if e["k"] == "repick"]
    return {"days": days, "checks": len(checks), "ok_pct": round(100 * ok / len(checks)) if checks else None,
            "repicks": len(repicks), "last_repick": max((e["t"] for e in repicks), default=None),
            "crashes": sum(1 for e in ev if e["k"] == "crash"),
            "ipset": sum(1 for e in ev if e["k"] == "ipset"), "uptime_h": round(up / 3600, 1),
            "switches": [(e["t"], e.get("to", "?")) for e in ev if e["k"] == "switch"]}
def daily(days: int = 7) -> list[dict]:
    """Per local day, oldest first: background checks, failed ones, bypass crashes and re-picks (the home chart)."""
    today = time.localtime()
    start = time.mktime((today.tm_year, today.tm_mon, today.tm_mday - days + 1, 0, 0, 0, 0, 0, -1))
    out = []
    for i in range(days):
        t = time.localtime(start + i * 86400 + 3 * 3600)  # +3 h: a DST jump can't slip into the previous day
        out.append({"day": time.strftime("%d.%m", t), "checks": 0, "fails": 0, "crashes": 0, "repicks": 0})
    for e in _load():
        try:
            t = time.localtime(e.get("t", 0))
        except (OSError, OverflowError, ValueError):
            continue
        key = time.strftime("%d.%m", t)
        d = next((d for d in out if d["day"] == key), None)
        if d is None or e.get("t", 0) < start:
            continue
        k = e.get("k")
        if k == "check":
            d["checks"] += 1
            d["fails"] += 0 if e.get("ok") else 1
        elif k == "crash":
            d["crashes"] += 1
        elif k == "repick":
            d["repicks"] += 1
    return out
