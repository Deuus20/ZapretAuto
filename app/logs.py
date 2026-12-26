"""File logging, crash capture and the "save problem report" zip."""
import json
import logging
import logging.handlers
import os
import platform
import re
import sys
import threading
import time
import traceback
import zipfile
from pathlib import Path

from . import paths

LOG_DIR = paths.DATA / "logs"
log = logging.getLogger("zapretauto")
_on_crash = None  # callable(str) set by the GUI to show a message
def setup() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # повторный вызов (тесты, перезапуск внутри процесса) не должен добавлять второй файл журнала
    if not any(isinstance(h, logging.handlers.RotatingFileHandler) for h in log.handlers):
        h = logging.handlers.RotatingFileHandler(LOG_DIR / "zapretauto.log", maxBytes=1_000_000, backupCount=3,
                                                 encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
    log.setLevel(logging.INFO)
    sys.excepthook = _excepthook
    threading.excepthook = lambda a: _excepthook(a.exc_type, a.exc_value, a.exc_traceback)
    from . import __version__
    log.info("start ZapretAuto %s, Windows %s", __version__, platform.version())


def tail(lines: int = 300) -> str:
    """Последние строки файла журнала для страницы «Журнал»: после перезапуска история не пропадает.

    Читаем ограниченный хвост (файл ротируется по 1 МБ), ошибки не должны ломать окно."""
    try:
        raw = (LOG_DIR / "zapretauto.log").read_bytes()[-300_000:]
    except OSError:
        return ""
    text = raw.decode("utf-8", "replace")
    rows = text.splitlines()
    if raw and len(raw) == 300_000 and rows:  # первая строка могла начаться с середины
        rows = rows[1:]
    return "\n".join(rows[-lines:])
def _excepthook(t, v, tb) -> None:
    text = "".join(traceback.format_exception(t, v, tb))
    log.error("unhandled exception:\n%s", text)
    if _on_crash:
        try:
            _on_crash(f"{t.__name__}: {v}")
        except Exception:  # noqa: BLE001
            pass
_USER_DIR = re.compile(r"(?i)([a-z]:[\\/]+users[\\/]+)[^\\/\"'\s]+")
def _redact(text: str) -> str:
    """Hide the Windows user name: в путях на любом диске и отдельным словом (например, в ответе curl)."""
    text = _USER_DIR.sub(r"\1<user>", text)
    user = os.environ.get("USERNAME", "")
    if user and len(user) >= 3:
        text = re.sub(rf"(?i)(?<![\w.-]){re.escape(user)}(?![\w.-])", "<user>", text)
    return text
_IP_TOKEN = re.compile(r"(?<![\w.:])[0-9A-Fa-f:.]{3,}(?![\w:])")
def _redact_public(text: str) -> str:
    """For a public GitHub issue: also hide every non-local IP (VPN servers, the user's own address).

    Адрес часто стоит с портом (`1.2.3.4:443`) или в скобках: порт сохраняем, адрес прячем, иначе разбор
    соединений в отчёте теряет смысл, а IP утекает."""
    import ipaddress
    def mask(m):
        token = m.group(0)
        candidates = [token]
        core, sep, port = token.rpartition(":")
        if sep and port.isdigit():  # `1.2.3.4:443`: сначала пробуем адрес без порта
            candidates.insert(0, core)
        for cand in candidates:
            try:
                a = ipaddress.ip_address(cand.strip("[]").rstrip("."))
            except ValueError:
                continue
            local = a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_unspecified
            if local:
                return token
            return f"<ip>{sep}{port}" if cand != token else "<ip>"
        return token
    return _IP_TOKEN.sub(mask, _redact(text))
ISSUE_URL_MAX = 7500  # GitHub drops prefilled issue text beyond ~8 KB of URL
def _engine_label() -> str:
    """The active engine and its version for the issue header and the report.

    Reports used to say «zapret 1.10.4» even while Flowseal 2.0.0 was running: the engine is the user's
    choice, and its own version is what a maintainer needs to see."""
    try:
        from . import engine as enginemod
        from . import settings as settingsmod
        e = enginemod.normalize(settingsmod.load_settings().get("engine"))
        title, ver = enginemod.title(e), enginemod.version(e)
    except Exception:  # noqa: BLE001 (a trimmed build has no updater: still produce a report)
        return "zapret"
    if not ver or ver in title:
        return title
    if ver == "не установлен":
        return f"{title} (не установлен)"
    return f"{title}, версия {ver}"
def issue_url(what: str = "", diag_results: list | None = None) -> str:
    """Prefilled GitHub issue: versions, the user's words, problems found by diagnostics and the log tail
    (as many last lines as fit). Opened in the browser; the user presses «Create»."""
    from urllib.parse import quote

    from . import __version__, tester
    from .updater import APP_REPO
    s = tester.chosen_strategy()
    head = [f"**Что не работает:** {what.strip() or '(не указано)'}", "",
            f"ZapretAuto {__version__} · {_engine_label()} · Windows {platform.version()}",
            f"Стратегия: {s.name if s else 'не выбрана'} · VPN: {tester.vpn_active() or 'нет'}"]
    probs = [f"- {r['label']}: {r['detail']}" for r in diag_results or [] if r.get("level") != "ok"]
    if probs:
        head += ["", "**Диагностика:**"] + probs
    try:
        lines = (LOG_DIR / "zapretauto.log").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    # The user types the title: it can contain their name or an IP just like the body, and the title is the
    # most visible part of a public issue. Redact it with the same rules.
    title = quote(_redact_public(f"[log] ZapretAuto {__version__}: {(what.strip() or 'не работает')[:60]}"))
    n = min(len(lines), 80)
    while True:
        body = "\n".join(head) + "\n\n**Журнал (последние строки):**\n```\n" + "\n".join(lines[-n:] if n else []) + "\n```\n"
        url = f"https://github.com/{APP_REPO}/issues/new?title={title}&body={quote(_redact_public(body))}"
        if len(url) <= ISSUE_URL_MAX or n == 0:
            return url
        n = max(0, n - 10)
def report_argv() -> list[str] | None:
    """Команда запуска winws для отчёта: у работающего обхода настоящая (с игровыми флагами), у
    выключенного, шаблон выбранной стратегии."""
    from . import runner, tester
    live = runner.running_argv()
    if live:
        return live
    s = tester.chosen_strategy()
    return s.argv() if s else None
def make_report(dest: Path, diag_results: list | None = None) -> Path:
    """Zip logs, diagnostics, settings and test results (user name redacted) for a bug report."""
    from . import __version__, tester
    from . import engine as enginemod
    from . import settings as settingsmod
    dest = Path(dest)
    e = enginemod.normalize(settingsmod.load_settings().get("engine"))
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        # both engine logs: the active one may be winws2.log, and a stale winws.log still helps explain a switch
        for f in sorted(LOG_DIR.glob("zapretauto.log*")) + sorted(LOG_DIR.glob("winws*.log")):
            z.writestr(f"logs/{f.name}", _redact(f.read_text(encoding="utf-8", errors="replace")))
        for name in ("settings.json", "results.json", "stats.json"):
            f = paths.DATA / name
            if f.exists():
                z.writestr(name, _redact(f.read_text(encoding="utf-8", errors="replace")))
        info = {"app": __version__, "engine": e, "engine_title": enginemod.title(e),
                "engine_version": enginemod.version(e), "windows": platform.version(),
                "time": time.strftime("%Y-%m-%d %H:%M:%S"), "vpn": tester.vpn_active(),
                "egress": tester.egress_adapter()}
        argv = report_argv()
        if argv:
            info["winws_argv"] = argv
        info["strategies"] = [x.name for x in enginemod.strategies_for(e)]
        from . import stats
        info["stability"] = [d for d in stats.daily(14) if d["checks"] or d["crashes"] or d["repicks"]]
        z.writestr("info.json", _redact(json.dumps(info, ensure_ascii=False, indent=1)))
        if diag_results is not None:
            z.writestr("diagnostics.json", _redact(json.dumps(diag_results, ensure_ascii=False, indent=1)))
    return dest
