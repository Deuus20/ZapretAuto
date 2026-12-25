"""Start/stop the selected bypass engine (winws.exe or winws2.exe), one at a time."""
import contextlib
import ctypes
import hashlib
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

import psutil

from . import paths, vpn
from .strategies import StrategyLike

EXES = ("winws.exe", "winws2.exe")  # winws2: Flowseal 2.x engine (winws2 + Lua)
_own_pid: int | None = None  # PID of the winws started by this process: отчёт берёт именно его
CREATE_NO_WINDOW = 0x08000000
ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000  # every captured game packet waits for winws: don't queue it behind the game
def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False
def _same_file(exe: str, want: Path) -> bool:
    """Тот же файл, даже если путь записан коротко (8.3) или в другом регистре."""
    try:
        return os.path.samefile(exe, want)
    except OSError:
        return str(Path(exe)).lower() == str(want).lower()


def kill_strays(exe: Path) -> None:
    """Kill winws of this very engine (same exe file) left by a .bat or a previous app run.

    Only the exact file: the other engine and foreign copies have different paths and stay."""
    try:
        for p in psutil.process_iter(["name"]):
            if (p.info["name"] or "").lower() not in EXES:
                continue
            try:
                running = p.exe()
            except (psutil.Error, OSError):
                continue
            if running and _same_file(running, exe):
                with contextlib.suppress(psutil.Error, OSError):
                    p.kill()
                    p.wait(3)
    except psutil.Error:
        pass
class Runner:
    def __init__(self, engine: str = "zapret1") -> None:
        self.engine = engine
        self.proc: subprocess.Popen | None = None
        self._out = None  # winws output file of the current run
        self._lock = threading.RLock()
        self.vpn_ips: set[str] = set()  # VPN servers left out of the capture filter at start
        self.unwatched: dict[Path, list[str] | None] = {}  # list files winws doesn't reload (slim())
    @property
    def running(self) -> bool:
        p = self.proc
        return p is not None and p.poll() is None
    def exit_code(self) -> int | None:
        """Код завершения текущего процесса (None, пока он жив или не запущен): нужен для разового
        повтора запуска после 0xC0000142 в подборе."""
        p = self.proc
        return p.poll() if p is not None else None
    def start(self, s: StrategyLike, game_tcp: bool = False, game_udp: bool = False,
              auto_hostlist: bool = False, skip: set[str] | frozenset[str] = frozenset()) -> None:
        """skip: servers of games switched off by hand, left out of the capture like VPN servers."""
        global _own_pid
        with self._lock:
            self.stop()
            try:
                self.vpn_ips = vpn.write_exclude()
            except Exception:  # noqa: BLE001
                self.vpn_ips = set()
            raw = s.argv(game_tcp, game_udp, auto_hostlist)
            if self.engine == "zapret1":
                paths.sync_lists()
                argv, self.unwatched = slim(raw)
                # VPN servers first: only 64 fit, and a dropped one put the whole tunnel back through winws
                argv = uncapture(argv, sorted(self.vpn_ips) + sorted(set(skip) - self.vpn_ips))
            else:
                paths.sync_lists(Path(raw[0]).parent.parent / "lists")
                self.unwatched = {}
                argv = raw
            log = output_file(self.engine)
            log.parent.mkdir(parents=True, exist_ok=True)
            kill_strays(Path(argv[0]))
            out = open(log, "wb")  # a file, not a PIPE: an undrained pipe would block winws
            self._out = out
            try:
                self.proc = subprocess.Popen(
                    argv, cwd=Path(argv[0]).parent, creationflags=CREATE_NO_WINDOW | ABOVE_NORMAL_PRIORITY_CLASS,
                    stdout=out, stderr=subprocess.STDOUT,
                )
            except BaseException:
                out.close()
                self._out = None
                raise
            _own_pid = getattr(self.proc, "pid", None)
    def stop(self) -> None:
        global _own_pid
        with self._lock:
            p = self.proc
            pid = getattr(p, "pid", None) if p is not None else None
            if p is not None and p.poll() is None:
                p.terminate()
                try:
                    p.wait(5)
                except subprocess.TimeoutExpired:
                    p.kill()
            self.proc = None
            if pid is not None and _own_pid == pid:
                _own_pid = None
            out = getattr(self, "_out", None)
            if out:
                out.close()
                self._out = None
PLACEHOLDERS = {"203.0.113.113/32", "domain.example.abc"}  # paths.USER_LISTS fillers: winws refuses empty lists
INLINE_MAX = 200  # entries: an exclude list this small goes on the command line instead of a file
LIVE = ("ipset-all.txt", "ipset-games.txt", "list-auto.txt")  # big or rewritten on the fly: stay files
def _entries(f: Path) -> list[str] | None:
    try:
        lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    return [e for e in (ln.split("#")[0].strip() for ln in lines) if e]
def slim(argv: list[str]) -> tuple[list[str], dict[Path, list[str] | None]]:
    """Fewer list files for winws. For every NEW connection winws (a Cygwin build) checks each list file of each
    profile for changes: 56 references cost ~3 ms per new flow, so a torrent client opening dozens of connections
    a second queued all captured traffic, game packets waited 0.4-1.9 s. Placeholder lists are dropped, small
    exclude lists inlined. Returns the new argv and the files it no longer watches with their entries: when one
    changes, winws must be restarted (stale())."""
    if Path(argv[0]).name.lower() != "winws.exe":
        return argv, {}
    out, snap, prof = [], {}, []
    def flush():
        for a in prof:
            opt, _, val = a.partition("=")
            f = Path(val)
            if opt not in ("--ipset", "--hostlist", "--ipset-exclude", "--hostlist-exclude") or f.name in LIVE:
                out.append(a)
                continue
            items = _entries(f)
            if items is None:
                out.append(a)
                continue
            real = [e for e in items if e not in PLACEHOLDERS]
            if opt in ("--ipset", "--hostlist"):  # an include list: dropping the only one would match everything
                same = [x for x in prof if x.startswith(opt + "=") and x != a]
                if real or not same:
                    out.append(a)
                    continue
            elif real and len(real) <= INLINE_MAX:
                out.append(("--ipset-exclude-ip=" if opt == "--ipset-exclude" else "--hostlist-exclude-domains=")
                           + ",".join(real))
            elif real:
                out.append(a)
                continue
            snap[f] = items
        prof.clear()
    out.append(argv[0])
    for a in argv[1:]:
        if a == "--new":
            flush()
            out.append(a)
        else:
            prof.append(a)
    flush()
    return out, snap
def stale(snap: dict[Path, list[str] | None]) -> bool:
    """A list file slim() took off winws changed since the start."""
    return any(_entries(f) != items for f, items in snap.items())
def uncapture(argv: list[str], ips: list[str] | set[str]) -> list[str]:
    """Leave VPN servers (and switched-off games) out of the WinDivert filter itself. The game ports (UDP 1024-65535) also matched a VPN's
    own tunnel (WireGuard/AmneziaWG), so every VPN packet went through winws in user mode: ~18% of a core and ping
    spikes in a game next to it. ipset-exclude only skips the desync; the packets were still captured. A game that
    works without the bypass is better off outside winws too: winws now and then holds every captured packet for
    0.4-1.9 s (seen in Valorant: ping spikes only with zapret on)."""
    if not ips or Path(argv[0]).name.lower() != "winws.exe":  # winws2 has its own filter options
        return argv
    f = paths.DATA / "logs" / "winws-filter.txt"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.unlink(missing_ok=True)
    try:  # winws writes the filter it would build from these options and exits (no driver, ~0.1 s)
        subprocess.run(argv + [f"--wf-save={f}"], cwd=Path(argv[0]).parent, capture_output=True, timeout=10,
                       creationflags=CREATE_NO_WINDOW)
        base = f.read_text(encoding="utf-8").strip()
    except (OSError, subprocess.TimeoutExpired):
        return argv
    # WinDivert has no negation of a group ("not (...)" is a parse error): spell it with "!=", IPv6 passes as is
    import ipaddress
    good = []
    for i in ips:  # one CIDR/IPv6 entry made the whole filter fail to compile: the exclusions were lost
        with contextlib.suppress(ValueError):
            good.append(str(ipaddress.IPv4Address(i)))
    vpn_ = " and ".join(f"ip.SrcAddr != {i} and ip.DstAddr != {i}" for i in good[:64])
    text = f"({base})\nand (ipv6 or ({vpn_}))\n"
    if not base or not compiles(text):  # a filter WinDivert rejects would leave the bypass down
        return argv
    f.write_text(text, encoding="utf-8")
    return [a for a in argv if not a.startswith(("--wf-tcp=", "--wf-udp=", "--wf-raw-part="))] + [f"--wf-raw=@{f}"]
_dll_lock = threading.Lock()
def windivert_dll(**kw):
    """Load WinDivert from a content-named copy in DATA, never from vendor/bin: a DLL loaded into
    our process can't be unloaded safely and would block the zapret updater renaming vendor/."""
    src = paths.BIN / "WinDivert.dll"
    body = src.read_bytes()
    # Каталог назван по содержимому ОБОИХ файлов: иначе pre-created папка с настоящей DLL и чужим
    # драйвером прошла бы проверку только DLL, а WinDivertOpen загрузил бы чужой .sys от админа.
    drvsrc = paths.BIN / "WinDivert64.sys"
    try:
        drvbody = drvsrc.read_bytes()
    except OSError:
        drvbody = b""
    digest = hashlib.sha256(body + b"\0" + drvbody).hexdigest()
    root = paths.DATA / "windivert"
    d = root / digest[:12]
    dll = d / "WinDivert.dll"
    with _dll_lock:
        d.mkdir(parents=True, exist_ok=True)
        for name, data in ((dll.name, body), ("WinDivert64.sys", drvbody)):
            if not data and name == "WinDivert64.sys":
                continue  # в урезанной сборке драйвера рядом может не быть
            dst = d / name
            try:
                same = dst.is_file() and dst.read_bytes() == data
            except OSError:
                same = False
            if not same:  # подменённый файл в data/: переписываем из проверенного vendor
                tmp = dst.with_name(dst.name + ".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, dst)
        if not drvbody:  # драйвера нет в сборке: чужой .sys в data/ не должен загружаться
            (d / "WinDivert64.sys").unlink(missing_ok=True)
        for old in root.iterdir():  # copies of older releases (fails harmlessly while one is loaded)
            if old != d:
                shutil.rmtree(old, ignore_errors=True)
    return ctypes.WinDLL(str(dll), **kw)
def compiles(flt: str) -> bool:
    try:
        f = windivert_dll().WinDivertHelperCompileFilter
        f.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        return bool(f(flt.encode(), 0, None, 0, None, None))  # layer 0: NETWORK, as winws opens it
    except (OSError, AttributeError):
        return False
def output_file(engine: str = "zapret1") -> Path:
    """What winws printed in its last run (errors such as a WinDivert driver that won't load)."""
    return paths.DATA / "logs" / ("winws.log" if engine == "zapret1" else "winws2.log")
def last_output(lines: int = 20, engine: str = "zapret1") -> str:
    try:
        text = output_file(engine).read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])
def running_argv(engine: str | None = None, pid: int | None = None) -> list[str] | None:
    """Командная строка запущенного winws, как её видит Windows: в отчёте нужна настоящая, с игровыми
    флагами, а не шаблон стратегии (по шаблону не видно, включён ли обход игр).

    Сначала свой процесс (PID, запущенный Runner): чужой winws из другой папки не должен попасть в отчёт.
    Если своего PID нет, ищем по exe выбранного движка; процесс с тем же именем, но из другой папки, - чужой."""
    own = _own_pid if pid is None else pid
    if own:
        try:
            p = psutil.Process(own)
            if (p.name() or "").lower() in EXES:
                cmd = p.cmdline()
                if cmd:
                    return list(cmd)
        except (psutil.Error, OSError):
            pass
    if engine is None:
        try:
            from .settings import load_settings
            engine = load_settings().get("engine")
        except Exception:  # noqa: BLE001 (отчёт не должен падать из-за настроек)
            engine = None
    from . import engine as enginemod
    eng = enginemod.normalize(engine)
    want: Path | None
    if eng == enginemod.ZAPRET1:
        want, want_name = paths.BIN / "winws.exe", "winws.exe"
    else:
        from . import engine2
        root = engine2.root()
        want = root / "bin" / "winws2.exe" if root else None
        want_name = "winws2.exe"
    fallback: list[str] | None = None
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() != want_name:
            continue
        try:
            cmd = p.cmdline()
        except (psutil.Error, OSError):
            continue
        if not cmd:
            continue
        try:
            exe = p.exe()
        except (psutil.Error, OSError, AttributeError):
            exe = None
        if want is not None and exe:
            if _same_file(exe, want):
                return list(cmd)
            continue  # чужой winws с тем же именем
        if fallback is None:  # exe не прочитать (права/тест): только по имени движка
            fallback = list(cmd)
    return fallback
SERVICE_ERRORS = ("service cannot be started", "она отключена", "не имеет связанных")
def windivert_service_error(output: str) -> bool:
    """winws не смог открыть драйвер: служба WinDivert отключена или помечена на удаление (Windows, код 1058)."""
    low = output.lower()
    return any(s in low for s in SERVICE_ERRORS) or re.search(r"error opening filter:\s*1058\b", low) is not None
def explain(output: str) -> str | None:
    """A human cause from winws' own words, or None."""
    low = output.lower()
    if "already running with the same filter" in low:
        return "уже запущен другой обход zapret (служба или .bat), закройте его или «Диагностика» → «Исправить»"
    m = re.search(r"error opening filter: (.*)", output, re.I)
    if m:
        why = m.group(1).strip()
        code = re.search(r"\b(\d{1,5})\b", why)
        c = int(code.group(1)) if code else None
        if windivert_service_error(why) or c == 1058:
            return ("служба драйвера WinDivert отключена или помечена на удаление, Windows не даёт её запустить; "
                    "программа попробует починить службу сама, иначе поможет только перезагрузка")
        if c == 577 or "hash" in why.lower() or "signature" in why.lower():
            return ("Windows не загрузила драйвер WinDivert (подпись не принята). Чаще всего мешает антивирус или "
                    "«Изоляция ядра → Целостность памяти»")
        if c == 5 or "denied" in why.lower() or "отказано" in why.lower():
            return "нет прав администратора для драйвера WinDivert, запустите ZapretAuto от администратора"
        if c == 2 or "not find" in why.lower() or "не удается найти" in why.lower():
            return "нет файла драйвера WinDivert, скорее всего, его удалил антивирус; добавьте папку в исключения"
        if c == 1275 or "blocked" in why.lower() or "заблокирован" in why.lower():
            return "драйвер WinDivert заблокирован системой или антивирусом"
        return f"драйвер WinDivert не запустился: {why[:120]}"
    m = re.search(r"cannot access (?:hostlist|ipset) file '([^']+)'", output)
    if m:
        return f"обход не может прочитать список {Path(m.group(1)).name}, проверьте антивирус"
    return None
