"""Detect game processes and collect their remote IPs into data/lists/ipset-games.txt."""
import contextlib
import ctypes
import ipaddress
import json
import os
import re
import socket
import statistics
import subprocess
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import psutil

from . import known_games, paths
from .diag import system_exe
from .settings import load_settings, save_settings

PLACEHOLDER = "203.0.113.113/32"
SKIP_PORTS = {80, 443}  # web/CDN traffic (launchers, login APIs) is covered by hostlists/ipset; desyncing it broke launchers
MAX_WEB_NETS = 512      # /24s of games' web/login servers kept out of the ipset-all profiles
# known login servers, so even a game's first launch logs in (the rest is learned from traffic)
KNOWN_WEB_NETS = set(known_games.WEB_NETS) | {"3.164.206.0/24", "3.171.214.0/24", "104.18.124.0/24",
                                                "104.18.125.0/24"}  # Wardogs login
KNOWN_WEB_HOSTS = ("game.live.wardogs.bulkhead.pragmaengine.com",)  # CloudFront: resolved at start, IPs rotate
LOGIN_GRACE = 120.0  # s after a game starts: no winws restarts, so logins are not cut off
GAME_DIRS = ("steamapps\\common", "\\epic games\\", "\\riot games\\", "\\battle.net\\", "\\ubisoft",
             "\\ea games\\", "\\gog games\\", "\\xboxgames\\")
# not \windowsapps\: every Microsoft Store app lives there (Claude, WhatsApp, ...); Store games are caught by
# their UDP traffic (_udp_game) like any other game outside launcher folders
NON_GAME_EXES = {
    "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "brave.exe", "vivaldi.exe", "yandex.exe",
    "browser.exe", "discord.exe", "update.exe", "steam.exe", "steamwebhelper.exe", "steamservice.exe",
    "epicgameslauncher.exe", "epicwebhelper.exe", "eosoverlayrenderer-win64-shipping.exe",
    "riotclientservices.exe", "riotclientux.exe", "riotclientuxrender.exe", "battle.net.exe", "agent.exe",
    "ubisoftconnect.exe", "upc.exe", "uplaywebcore.exe", "eadesktop.exe", "origin.exe", "galaxyclient.exe",
    "svchost.exe", "system", "winws.exe", "python.exe", "pythonw.exe", "telegram.exe", "spotify.exe",
    "msedgewebview2.exe", "onedrive.exe", "teams.exe", "slack.exe", "gamingservices.exe",
    "gamingservicesnet.exe", "xboxpcapp.exe", "crashpad_handler.exe", "unitycrashhandler64.exe",
    "unitycrashhandler32.exe", "easyanticheat_eos_setup.exe", "vc_redist.x64.exe", "dxsetup.exe",
}
# apps with lots of UDP to public IPs that are not games
UDP_NON_GAME_EXES = {
    "qbittorrent.exe", "utorrent.exe", "bittorrent.exe", "transmission-qt.exe", "deluge.exe", "tixati.exe",
    "zoom.exe", "skype.exe", "whatsapp.exe", "viber.exe", "ms-teams.exe", "anydesk.exe", "teamviewer.exe",
    "rustdesk.exe", "parsecd.exe", "obs64.exe", "nvcontainer.exe", "amneziavpn.exe", "amneziavpn-service.exe",
    "wireguard.exe", "openvpn.exe", "radmin_vpn.exe", "rvcontrolsvc.exe", "hamachi-2.exe", "zerotier-one_x64.exe",
    "nekoray.exe", "v2rayn.exe", "xray.exe", "sing-box.exe", "hiddify.exe", "claude.exe", "node.exe",
    # calls: their media peers must not get game fakes (Discord/Telegram forks and Store builds included)
    "whatsapp.root.exe", "signal.exe", "discordptb.exe", "discordcanary.exe", "vesktop.exe", "legcord.exe",
    "ayugram.exe", "kotatogram.exe", "64gram.exe", "materialgram.exe", "telegram.exe", "element.exe",
    "max.exe", "vk calls.exe", "vkcalls.exe", "mumble.exe", "teamspeak.exe", "ts3client_win64.exe",
    "msedgewebview2.exe", "chrome.exe", "msedge.exe", "firefox.exe", "yandex.exe", "browser.exe", "opera.exe",
}
# clients that stay open in the background: their servers go through the bypass, but they are never «играете»
# (that label also holds back updates and winws restarts). Riot Client keeps its chat on TCP 5223 for hours.
NOT_PLAYING_EXES = {"riot client.exe", "riotclientservices.exe", "riotclientux.exe", "riotclientuxrender.exe"}
UDP_GAME_WINDOW = 600.0  # s: those peers must be seen within this time
UDP_GAME_MIN_IPS = 3     # distinct public UDP peers before an unknown exe is treated as a game
# A new server must reach the ipset before the game gives up on it. It was «5 s of quiet after the last new
# IP» on a 3 s loop: a login burst kept resetting the wait, the list lagged behind the game and it took several
# relaunches to get in. Now a captured flow wakes the loop at once and the ipset is written first (settings.json
# after it); a burst is batched by MIN_RESTART_GAP. winws re-reads a changed ipset file by itself.
DEBOUNCE = 0.0           # s from the first new IP of a burst to writing the ipset
MIN_RESTART_GAP = 0.25   # s between ipset rewrites
DIVERT_RETRY = 300.0     # s between attempts to (re)open WinDivert flow capture
FAST_INTERVAL = 0.5      # s, idle loop with WinDivert flow capture (new flows wake it earlier)
PSUTIL_EVERY = 60.0      # s, flow layer sees only new flows: pick up already-open connections
NAMES_EVERY = 5.0        # s, process scan to notice a game has exited (a full scan every 0.5 s ate ~3% CPU)
MAX_IPS_PER_GAME = 256
MAX_PROFILE_DOMAINS = 50
IP_TTL = 7 * 86400       # s; a server the game has not talked to for a week leaves its list (servers rotate)
# Valve's Steam Datagram Relay networks (AS32590). SDR games (Wardogs, Deadlock, CS2, Dota 2) ping many relays
# whose addresses rotate: learned one by one, a new relay went without the bypass until a few relaunches had
# collected it. The whole nets go in once a game is seen using them.
VALVE_SDR_NETS = paths.VALVE_NETS
# CDN fronts (Cloudflare, Fastly) are web/login servers, never game servers, and desync breaks them: Wardogs'
# login (Cloudflare) learned on a non-443 port hung the login until the list was cleared. Never learned.
CDN_NETS = ("103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "104.16.0.0/13", "104.24.0.0/14",
            "108.162.192.0/18", "131.0.72.0/22", "141.101.64.0/18", "162.158.0.0/15", "172.64.0.0/13",
            "173.245.48.0/20", "188.114.96.0/20", "190.93.240.0/20", "197.234.240.0/22", "198.41.128.0/17",
            "151.101.0.0/16", "199.232.0.0/16")
_SDR = [ipaddress.ip_network(n) for n in VALVE_SDR_NETS]
_CDN = [ipaddress.ip_network(n) for n in CDN_NETS]
# DNS and DoH resolvers are not game servers: a game's lookup goes there, and desyncing 1.1.1.1 or 8.8.8.8
# breaks name resolution for every program on the PC. They used to be learned from TCP 443 flows.
DNS_NETS = ("1.1.1.1/32", "1.0.0.1/32", "8.8.8.8/32", "8.8.4.4/32", "9.9.9.9/32", "149.112.112.112/32",
            "77.88.8.8/32", "77.88.8.1/32", "94.140.14.14/32", "94.140.15.15/32", "76.76.2.0/24")
_DNS = [ipaddress.ip_network(n) for n in DNS_NETS]
PID_TTL = 30.0           # s; Windows reuses PIDs, so cached exe names expire
SYSTEM_DIRS = ("\\windows\\", "\\microsoft\\edge\\", "\\google\\chrome\\", "\\windowsapps\\microsoft.",
               "\\windowsapps\\microsoftcorporationii.", "\\windowsapps\\spotifyab.",
               "\\windowsapps\\5319275a.", "\\windowsapps\\telegram")
CREATE_NO_WINDOW = 0x08000000
def classify(path: str | None, settings: dict | None = None) -> bool:
    """True if process exe path looks like a game."""
    if not path:
        return False
    s = settings or {}
    p = path.lower().replace("/", "\\")
    exe = p.rsplit("\\", 1)[-1]
    if exe in {x.lower() for x in s.get("games_ignore", [])}:
        return False
    if exe in {x.lower().replace("/", "\\").rsplit("\\", 1)[-1] for x in s.get("games_force", [])}:
        return True  # entries may be exe names or full paths
    if exe in {x.lower() for x in s.get("games", {})} and "launcher" not in exe:
        return True  # detected earlier (e.g. by UDP heuristic)
    if exe in NON_GAME_EXES or "launcher" in exe:
        return False
    if any(d in p for d in SYSTEM_DIRS):
        return False
    return any(d in p for d in GAME_DIRS)
def display_name(exe: str, path: str | None = "") -> str:
    """Human name of a game: its Steam/Epic folder ("Wardogs"), else the exe without build suffixes."""
    p = (path or "").replace("/", "\\")
    m = re.search(r"\\(?:steamapps\\common|epic games|riot games|gog games|xboxgames)\\([^\\]+)\\", p, re.I)
    if m:
        return m.group(1)
    base = p.rsplit("\\", 1)[-1]
    if base.lower() == exe.lower():
        exe = base  # the path keeps the original case ("MyGame.exe"); keys are lower-case
    name = exe[:-4] if exe.lower().endswith(".exe") else exe
    name = re.sub(r"(?i)([-_](win(32|64)|x64|x86|shipping|dx1[12]|vulkan))+$", "", name)
    name = re.sub(r"(?i)client$", "", name) or name
    return name[:1].upper() + name[1:]
def web_client(path: str | None, settings: dict | None = None) -> bool:
    """Game or its launcher (anything in a game dir), or a program the user said the bypass breaks
    (settings apps_exclude): its 80/443 servers must not be desynced."""
    p = (path or "").lower().replace("/", "\\")
    exe = p.rsplit("\\", 1)[-1]
    if exe and exe in {x.lower() for x in (settings or {}).get("apps_exclude", [])}:
        return True
    if classify(path, settings):
        return True
    return (exe not in NON_GAME_EXES and exe not in {x.lower() for x in (settings or {}).get("games_ignore", [])}
            and not any(d in p for d in SYSTEM_DIRS) and any(d in p for d in GAME_DIRS))
def public_ipv4(ip: str) -> bool:
    try:
        a = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return a.is_global and not a.is_multicast
def _is_server_ip(ip: str, port: int, banned: set[str]) -> bool:
    """Адрес сервера игры: публичный IPv4, не забаненный и не служебный порт (DNS/NTP/DoT игры, не её сервер).

    IPv6 сюда не проходит намеренно: движок и списки winws работают с IPv4, и адрес вида 2a00::1 в ipset
    сломал бы стратегию."""
    return public_ipv4(ip) and ip not in banned and port >= 1024


_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")


def _port_in(spec: str, port: int) -> bool:
    """Порт в списке вида '1024-1934,1936-65535'."""
    for part in spec.split(","):
        lo, _, hi = part.partition("-")
        if int(lo) <= port <= int(hi or lo):
            return True
    return False


def clean_profiles(raw) -> dict[str, dict]:
    """Привести профили игр к безопасному виду: только известные ключи, валидные порты и домены.

    Профиль: {"ports_tcp", "ports_udp", "domains", "web_bypass"}. Пустой список портов значит
    «как в общих настройках», web_bypass None — «как games_web_bypass»."""
    from .strategies import valid_ports
    out: dict[str, dict] = {}
    if not isinstance(raw, dict):
        return out
    for exe, p in raw.items():
        if not isinstance(exe, str) or not exe or not isinstance(p, dict):
            continue
        tcp = str(p.get("ports_tcp") or "").replace(" ", "")
        udp = str(p.get("ports_udp") or "").replace(" ", "")
        tcp = tcp if tcp and valid_ports(tcp) else ""
        udp = udp if udp and valid_ports(udp) else ""
        domains = [str(d).strip().lower() for d in (p.get("domains") or [])
                   if isinstance(d, str) and _DOMAIN_RE.match(d.strip().lower())]
        domains = list(dict.fromkeys(domains))[:MAX_PROFILE_DOMAINS]
        wb = p.get("web_bypass")
        if not isinstance(wb, bool):
            wb = None
        if tcp or udp or domains or wb is not None:
            item = {"ports_tcp": tcp, "ports_udp": udp, "domains": domains}
            if wb is not None:
                item["web_bypass"] = wb
            out[exe.lower()] = item
    return out
class _Addr(ctypes.Structure):
    """WINDIVERT_ADDRESS (2.2), FLOW view of the 64-byte union."""
    _fields_ = [("Timestamp", ctypes.c_int64), ("Bits", ctypes.c_uint32), ("Reserved2", ctypes.c_uint32),
                ("EndpointId", ctypes.c_uint64), ("ParentEndpointId", ctypes.c_uint64),
                ("ProcessId", ctypes.c_uint32), ("LocalAddr", ctypes.c_uint32 * 4),
                ("RemoteAddr", ctypes.c_uint32 * 4), ("LocalPort", ctypes.c_uint16),
                ("RemotePort", ctypes.c_uint16), ("Protocol", ctypes.c_uint8),
                ("_pad", ctypes.c_uint8 * 7)]
BAN_TTL = 3 * 86400  # one slow re-measure (a busy evening, a server hiccup) must not ban a server for good
def active_bans(settings: dict) -> set[str]:
    """Servers rolled back in the last BAN_TTL; older bans (and ones from before the timestamps) expire."""
    when = settings.get("games_bad_time") or {}
    now = time.time()
    return {ip for ip in settings.get("games_bad_ips", []) if now - when.get(ip, 0) < BAN_TTL}
def _v4(a) -> str | None:
    w = list(a)
    # IPv4-mapped ::ffff:x.x.x.x stored as host-order words
    if w[1] == 0xFFFF and w[2] == 0 and w[3] == 0:
        v = w[0]
    elif w[2] == 0xFFFF and w[1] == 0 and w[0] == 0:
        v = w[3]
    else:
        return None
    return str(ipaddress.IPv4Address(v))
def _in(ip: str, nets: list) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in n for n in nets)
def valve_sdr(ip: str) -> bool:
    return _in(ip, _SDR)
def cdn(ip: str) -> bool:
    return _in(ip, _CDN)
def dns_resolver(ip: str) -> bool:
    """True for public DNS/DoH resolvers: they must never reach the game ipset."""
    return _in(ip, _DNS)
def _sort_key(x: str) -> tuple[int, ...]:
    """Numeric order of "1.2.3.4" and "1.2.3.0/24" (string order would put .10 before .9)."""
    return tuple(int(o) for o in re.split(r"[./]", x)[:4])
def _group(ips: set[str]) -> set[str]:
    """Collapse >=4 IPs of one /24 into the /24."""
    by24 = defaultdict(list)
    out = set()
    for ip in ips:
        by24[ip.rsplit(".", 1)[0]].append(ip)
    for pre, lst in by24.items():
        if len(lst) >= 4:
            out.add(f"{pre}.0/24")
        else:
            out.update(lst)
    return out
def tcp_latency(ip: str, port: int, timeout: float = 2.0, n: int = 3) -> float | None:
    """Median TCP connect time in ms over n tries; None if no try succeeded."""
    vals = []
    for _ in range(n):
        t0 = time.perf_counter()
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                vals.append((time.perf_counter() - t0) * 1000)
        except OSError:
            pass
    return statistics.median(vals) if len(vals) >= (n // 2 + 1) else None
def is_degraded(before: float | None, after: float | None) -> bool:
    """True if TCP connect got worse after desync. No baseline = no judgement."""
    if before is None:
        return False
    if after is None:
        return True
    return after > before * 1.5 and after - before > 30
class GameWatcher(threading.Thread):
    def __init__(self, on_change: Callable[[], None], log: Callable[[str], None] = print, interval: float = 3.0):
        super().__init__(daemon=True, name="GameWatcher")
        self.on_change, self.log, self.interval = on_change, log, interval
        self._stop_ev = threading.Event()
        self._lock = threading.Lock()
        self._games: dict[str, dict] = {}
        self._udp_hits: dict[str, dict[str, float]] = {}
        self._events: list[tuple[int, str, int, int]] = []  # (pid, ip, port, 6=tcp/17=udp)
        self._ev_lock = threading.Lock()
        self._open_flows: dict[int, int] = {}  # WinDivert EndpointId -> pid of open game (non-web) flows
        self._names: tuple[float, set[str]] = (0.0, set())
        self._handle = None
        self._dll = None
        self._pending_since: float | None = None
        self._flush_fails = 0
        self._wake = threading.Event()  # set by the flow capture: process new servers now, not at the next tick
        self._dirty = False             # settings.json is behind the in-memory lists (written after the ipset)
        self._last_written: str | None = None
        self._last_web: str | None = None
        self._pid_cache: dict[int, tuple[tuple[str | None, str | None], float]] = {}
        self._pool = ThreadPoolExecutor(4, thread_name_prefix="gamewatch")
        self._flush_lock = threading.Lock()
        self._persist_lock = threading.Lock()  # снимок и запись settings.json: не дать старому снимку затереть новый
        self._last_restart = 0.0
        self._pinging: set[str] = set()
        self._ping: dict[str, float | None] = {}
        self._base: dict[str, tuple[int, float, str]] = {}  # ip -> (port, ms, exe) baseline before desync
        self._measuring: set[str] = set()
        self._checked: dict = {}
        self._db_games: dict[str, set[str]] = {}  # shared base (games-db.json): servers others have seen
        self._profiles: dict[str, dict] = clean_profiles(load_settings().get("games_profiles"))
        self._profile_ips: dict[str, set[str]] = {}  # resolved domains of per-game profiles
        self._game_web: dict[str, set[str]] = {}  # exe -> its web/login /24s (per-game exclusion)
        self.rollback_delay = 15.0
        self.measure = tcp_latency
        st = load_settings()
        if st.get("games_schema", 1) < 2:  # v1 collected 80/443 CDN addresses too: start over once
            save_settings(games={k: {"path": v.get("path", ""), "ips": []} for k, v in st.get("games", {}).items()},
                          games_schema=2)
        st = load_settings()
        if st.get("games_schema", 1) < 3:  # v2 took every Microsoft Store app for a game: real ones come back by UDP
            forced = {x.lower().replace("/", "\\").rsplit("\\", 1)[-1] for x in st.get("games_force", [])}
            save_settings(games={k: v for k, v in st.get("games", {}).items()
                                 if k in forced or "\\windowsapps\\" not in v.get("path", "").lower()},
                          games_schema=3)
        self._web_nets: set[str] = set(load_settings().get("games_web", [])) | KNOWN_WEB_NETS
        # game_capture off: servers are still collected (to keep them out of the ipset-all ranges and to show
        # them), but never added to the bypass; games_exclude: the same per game
        self._capture = bool(load_settings().get("game_capture", True))
        self._excluded = {str(x).lower() for x in load_settings().get("games_exclude", [])}
        now = time.time()
        for exe, g in load_settings().get("games", {}).items():
            ips = set(g.get("ips", []))
            sdr = (bool(g.get("sdr")) or any(valve_sdr(ip) for ip in ips)  # shipped SDR games: even after a reset
                   or any(valve_sdr(ip) for ip in known_games.GAME_IPS.get(exe, ())))
            ips = {ip for ip in ips if not valve_sdr(ip) and not cdn(ip)}  # SDR: whole nets; CDN: never
            seen = g.get("seen") or {}
            web = {n for n in (g.get("web") or []) if isinstance(n, str) and n.endswith(".0/24")
                   and public_ipv4(n[:-3])}
            if web:
                self._game_web[exe] = web
            self._games[exe] = {"path": g.get("path", ""), "ips": ips, "sdr": sdr, "active": False, "ping_ms": None,
                                "manual": bool(g.get("manual")),
                                "seen": {ip: float(seen.get(ip, now)) for ip in ips}}  # older lists: from now
        self._expire(now)
        self._last_expire = self._last_seen_save = now
        try:
            self._last_written = (paths.LISTS / "ipset-games.txt").read_text(encoding="utf-8")
            self._last_web = (paths.LISTS / "ipset-exclude-games.txt").read_text(encoding="utf-8")
        except OSError:
            pass
    # ---- public
    def stop(self) -> None:
        self._stop_ev.set()
        self._wake.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
        h, dll = self._handle, self._dll
        if h is not None and dll is not None:
            self._handle = None
            with contextlib.suppress(Exception):
                dll.WinDivertClose(h)
    def games(self) -> dict[str, dict]:
        with self._lock:
            return {k: {"path": v["path"], "ips": set(v["ips"]), "active": v["active"],
                        "ping_ms": v["ping_ms"], "started": v.get("started", 0),
                        "manual": bool(v.get("manual")),
                        "excluded": k in self._excluded or not self._capture}
                    for k, v in self._games.items()}
    def web_nets(self) -> list[str]:
        """Login/web nets learned on this PC (for sharing; shipped and shared ones are left out)."""
        with self._lock:
            return sorted(self._web_nets - KNOWN_WEB_NETS)
    def _seed(self, exe: str) -> set[str]:
        return set(known_games.GAME_IPS.get(exe, ())) | self._db_games.get(exe, set())
    def add_manual(self, path: str) -> str:
        """Add a game picked by hand (shown at once; its servers are collected when it runs)."""
        exe = path.replace("/", "\\").rsplit("\\", 1)[-1].lower()
        with self._lock:
            g = self._games.setdefault(exe, {"path": path, "ips": set(), "active": False, "ping_ms": None})
            g["path"] = path
            g["manual"] = True  # добавлена вручную: показывать, даже пока серверов нет
        self._persist_settings()
        return exe
    def set_capture(self, on: bool) -> None:
        """Switch «перехватывать подключения игр»: off leaves every game's servers out of the bypass."""
        with self._lock:
            self._capture = bool(on)
        self._refresh()
    def set_excluded(self, exe: str, on: bool) -> None:
        """One game's servers: in the bypass (False) or left alone (True). The caller saves settings."""
        with self._lock:
            if on:
                self._excluded.add(exe.lower())
            else:
                self._excluded.discard(exe.lower())
        self._refresh()
    def set_profiles(self, profiles: dict) -> None:
        """Применить профили игр (после правки в окне): порты/сайты и домены начинают работать сразу."""
        self._profiles = clean_profiles(profiles)
        if self._profiles:
            threading.Thread(target=self._resolve_profile_domains, daemon=True,
                             name="GameWatchProfiles").start()
        self._refresh()
    def _port_allowed(self, exe: str, port: int, proto: int) -> bool:
        """Порт входит в профиль игры? Без списка портов ограничения нет."""
        p = self._profiles.get(exe.lower())
        if not p:
            return True
        spec = p.get("ports_udp" if proto == 17 else "ports_tcp") or ""
        return not spec or _port_in(spec, port)
    def _resolve_profile_domains(self) -> None:
        """Разрешить домены профилей в IP и добавить их серверам игры. Сеть может быть недоступна:
        тогда просто ничего не меняем, остальные серверы продолжат собираться из трафика."""
        if not self._profiles:
            self._profile_ips = {}
            return
        found: dict[str, set[str]] = {}
        for exe, p in self._profiles.items():
            for domain in p.get("domains") or ():
                try:
                    infos = socket.getaddrinfo(domain, 443, socket.AF_INET, socket.SOCK_STREAM)
                except OSError:
                    continue
                for info in infos:
                    ip = str(info[4][0])
                    if public_ipv4(ip):
                        found.setdefault(exe, set()).add(ip)
        with self._lock:
            self._profile_ips = found
            now = time.time()
            changed = False
            for exe, ips in found.items():
                g = self._games.get(exe)
                if g is None:
                    continue
                for ip in sorted(ips):
                    if self._add_ip(g, ip, now):
                        changed = True
            if changed:
                if not self._pending_since:
                    self._pending_since = now
                self._dirty = True
    def _refresh(self) -> None:
        """Rewrite both lists now: a toggle must take effect without waiting for new traffic."""
        try:
            self._flush()
        except OSError as e:  # a locked list: the run loop retries; the settings stay as chosen
            self.log(f"gamewatch: списки не обновлены: {e}")
            if not self._pending_since:
                self._pending_since = time.time()
            self._wake.set()
    @staticmethod
    def _add_ip(g: dict, ip: str, now: float) -> bool:
        """Remember a game server (caller holds the lock); True if the ipset must change. A full list drops the
        server unseen the longest instead of refusing the new one."""
        if cdn(ip) or dns_resolver(ip):
            return False
        if valve_sdr(ip):
            new = not g.get("sdr")
            g["sdr"] = True
            return new
        seen = g.setdefault("seen", {})
        if ip in g["ips"]:
            seen[ip] = now
            return False
        if len(g["ips"]) >= MAX_IPS_PER_GAME:
            old = min(g["ips"], key=lambda i: seen.get(i, 0))
            g["ips"].discard(old)
            seen.pop(old, None)
        g["ips"].add(ip)
        seen[ip] = now
        return True
    def _expire(self, now: float) -> bool:
        """Drop servers no game has talked to for IP_TTL. True if any went."""
        gone = False
        with self._lock:
            for g in self._games.values():
                seen = g.setdefault("seen", {})
                old = {ip for ip in g["ips"] if now - seen.get(ip, now) > IP_TTL}
                if old:
                    g["ips"] -= old
                    for ip in old:
                        seen.pop(ip, None)
                        self._base.pop(ip, None)
                    gone = True
        return gone
    def reset_game(self, exe: str) -> None:
        """Drop all learned IPs of a game."""
        with self._lock:
            g = self._games.get(exe)
            if not g:
                return
            for ip in g["ips"]:
                self._base.pop(ip, None)
            g["ips"].clear()
            g.get("seen", {}).clear()
        self._persist_settings()
        self._refresh()
    def _measure_base(self, ip: str, port: int, exe: str) -> None:
        try:
            ms = self.measure(ip, port)
            if ms is not None:
                with self._lock:
                    self._base[ip] = (port, ms, exe)
        finally:
            with self._lock:
                self._measuring.discard(ip)
    def _schedule_rollback(self) -> None:
        with self._lock:
            todo = {ip: v for ip, v in self._base.items() if ip not in self._checked}
            self._checked.update(todo)
        if todo:
            threading.Thread(target=self._rollback_check, args=(todo,), daemon=True).start()
    def _rollback_check(self, todo: dict[str, tuple[int, float, str]]) -> None:
        try:
            self._rollback_check_inner(todo)
        except Exception as e:  # a bare thread: without this it died with a traceback nobody sees
            self.log(f"gamewatch: rollback error: {e}")
    def _rollback_check_inner(self, todo: dict[str, tuple[int, float, str]]) -> None:
        if self._stop_ev.wait(self.rollback_delay):
            return
        bad = []
        for ip, (port, before, exe) in todo.items():
            with self._lock:
                if ip not in self._games.get(exe, {}).get("ips", ()):
                    continue
            after = self.measure(ip, port)
            if is_degraded(before, after):
                bad.append((ip, exe))
        if not bad:
            return
        s = load_settings()
        banned = set(s.get("games_bad_ips", []))
        when = dict(s.get("games_bad_time") or {})
        now = time.time()
        with self._lock:
            for ip, exe in bad:
                banned.add(ip)
                when[ip] = now
                self._games[exe]["ips"].discard(ip)
                self._games[exe].get("seen", {}).pop(ip, None)
                self.log(f"откат IP {ip} для {exe}")
        save_settings(games_bad_ips=sorted(banned), games_bad_time=when)
        self._persist_settings()
        self._flush()
    # ---- flow capture
    def _open_divert(self, quiet: bool = False) -> bool:
        try:
            from .runner import windivert_dll
            dll = windivert_dll(use_last_error=True)
            dll.WinDivertOpen.restype = ctypes.c_void_p
            dll.WinDivertOpen.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int16, ctypes.c_uint64]
            dll.WinDivertRecv.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                                          ctypes.c_void_p, ctypes.POINTER(_Addr)]
            dll.WinDivertRecv.restype = ctypes.c_int
            dll.WinDivertClose.argtypes = [ctypes.c_void_p]
            h = dll.WinDivertOpen(b"true", 2, 0, 1 | 4)
            if h in (None, ctypes.c_void_p(-1).value):
                if not quiet:
                    self.log(f"gamewatch: WinDivertOpen failed (err {ctypes.get_last_error()})")
                return False
            self._dll, self._handle = dll, h
            return True
        except Exception as e:
            if not quiet:
                self.log(f"gamewatch: WinDivert unavailable: {e}")
            return False
    def _recv_loop(self) -> None:
        a = _Addr()
        dll, h = self._dll, self._handle
        if dll is None or h is None:
            return
        while not self._stop_ev.is_set() and self._handle is not None:
            if not dll.WinDivertRecv(h, None, 0, None, ctypes.byref(a)):
                if not self._stop_ev.is_set():  # driver stopped/handle broken: psutil until run() reopens it
                    self.log(f"gamewatch: WinDivert capture stopped (err {ctypes.get_last_error()})")
                    self._handle = None
                    with contextlib.suppress(Exception):
                        dll.WinDivertClose(h)
                break
            event = (a.Bits >> 8) & 0xFF
            outbound = (a.Bits >> 17) & 1
            if event not in (1, 2) or not outbound or a.Protocol not in (6, 17):
                continue
            ip = _v4(a.RemoteAddr)
            if ip is None:
                continue
            if event == 2:  # flow closed: a game that left its match (Roblox back in its menu) has none left
                with self._ev_lock:
                    self._open_flows.pop(a.EndpointId, None)
                continue
            with self._ev_lock:
                if a.RemotePort not in SKIP_PORTS and public_ipv4(ip):
                    self._open_flows[a.EndpointId] = a.ProcessId
                    if len(self._open_flows) > 20000:  # deletions missed (driver restart): start over
                        self._open_flows.clear()
                self._events.append((a.ProcessId, ip, a.RemotePort, a.Protocol))
                del self._events[:-5000]
            self._wake.set()
    def _poll_psutil(self) -> list[tuple[int, str, int, int]]:
        out = []
        try:
            for c in psutil.net_connections("inet"):
                if c.raddr and c.pid and c.family.name == "AF_INET":
                    out.append((c.pid, c.raddr.ip, c.raddr.port, 17 if c.type == socket.SOCK_DGRAM else 6))
        except Exception as e:
            self.log(f"gamewatch: psutil failed: {e}")
        return out
    # ---- logic
    def _proc(self, pid: int) -> tuple[str | None, str | None]:
        hit = self._pid_cache.get(pid)
        if hit and time.time() - hit[1] < PID_TTL:
            return hit[0]
        try:
            p = psutil.Process(pid)
            r = (p.name().lower(), p.exe())
        except Exception:
            return (None, None)
        self._pid_cache[pid] = (r, time.time())
        if len(self._pid_cache) > 2000:
            self._pid_cache.clear()
        return r
    def _ping_ip(self, ip: str) -> None:
        ms = None
        try:
            out = subprocess.run([system_exe("ping.exe"), "-n", "2", "-w", "800", ip], capture_output=True, timeout=10,
                                 creationflags=CREATE_NO_WINDOW).stdout.decode("cp866", "ignore")
            last = [ln for ln in out.splitlines() if "=" in ln]
            m = re.search(r"(\d+)\D{0,4}$", last[-1].strip()) if last else None
            ms = float(m.group(1)) if m and "TTL" not in last[-1] and "ttl" not in last[-1].lower() else None
        except Exception:
            pass
        with self._lock:
            self._ping[ip] = ms
            for g in self._games.values():
                if ip in g["ips"]:
                    vals = [v for i in g["ips"] if (v := self._ping.get(i)) is not None]
                    g["ping_ms"] = min(vals) if vals else None
        self._pinging.discard(ip)
    def _udp_game(self, exe: str, path: str | None, ip: str, port: int, proto: int, settings: dict) -> bool:
        """Heuristic for games outside known launcher dirs: UDP to several public peers on high ports."""
        p = (path or "").lower()
        if (proto != 17 or port < 1024 or exe in NON_GAME_EXES or exe in UDP_NON_GAME_EXES
                or any(d in p for d in SYSTEM_DIRS)
                or exe in {x.lower() for x in settings.get("games_ignore", [])}):
            return False
        now = time.time()
        hits = self._udp_hits.setdefault(exe, {})
        hits[ip] = now
        for old in [k for k, t in hits.items() if now - t > UDP_GAME_WINDOW]:
            del hits[old]  # a burst marks a game; three peers over a week (sync tools, updaters) do not
        if len(hits) >= UDP_GAME_MIN_IPS:
            if exe not in self._games:
                self.log(f"игра определена по UDP-трафику: {exe}")
            return True
        return False
    def _process(self, events: list[tuple[int, str, int, int]]) -> None:
        settings = load_settings()
        seen_active: set[str] = set()
        new_ip = new_web = False
        banned = active_bans(settings)
        if len(self._udp_hits) > 500:
            self._udp_hits.clear()
        if len(self._ping) > 5000:
            self._ping.clear()
        for pid, ip, port, proto in set(events):
            if port in SKIP_PORTS and public_ipv4(ip):
                net = ip.rsplit(".", 1)[0] + ".0/24"
                exe, path = self._proc(pid)
                if exe in self._games and classify(path, settings):
                    seen_active.add(exe)  # a game logging in talks only 443: it runs (grace, no updates)
                with self._lock:
                    # Свои сайты игры запоминаем по exe: их можно исключить для одной игры (или
                    # автоматически, когда игра выведена из обхода), не трогая остальные.
                    if exe and (exe in self._games or web_client(path, settings)):
                        own = self._game_web.setdefault(exe, set())
                        if net not in own:
                            own.add(net)
                            new_web = True
                    if (net not in self._web_nets and len(self._web_nets) < MAX_WEB_NETS
                            and exe and web_client(path, settings)):
                        self._web_nets.add(net)
                        new_web = True
                continue
            if not _is_server_ip(ip, port, banned):
                continue
            exe, path = self._proc(pid)
            if not exe or not (classify(path, settings) or self._udp_game(exe, path, ip, port, proto, settings)):
                continue
            if not self._port_allowed(exe, port, proto):
                continue  # у игры свой список портов: остальные её соединения не считаем серверами
            seen_active.add(exe)
            now = time.time()
            with self._lock:
                if exe not in self._games:  # first sight of a known game: its servers are known already
                    g = self._games[exe] = {"path": path, "ips": set(), "seen": {}, "active": True, "ping_ms": None}
                    for sip in list(self._seed(exe))[:MAX_IPS_PER_GAME]:
                        self._add_ip(g, sip, now)
                    for sip in sorted(self._profile_ips.get(exe, ())):
                        self._add_ip(g, sip, now)
                    new_ip = new_ip or bool(g["ips"] or g.get("sdr"))
                g = self._games[exe]
                g.setdefault("started", now)
                g["path"] = path
                if self._add_ip(g, ip, now):
                    new_ip = True
                    if (proto == 6 and ip in g["ips"] and ip not in self._base  # tcp_latency can't time UDP
                            and ip not in self._measuring and ip not in self._checked):
                        self._measuring.add(ip)
                        self._pool.submit(self._measure_base, ip, port, exe)
            if ip not in self._ping and ip not in self._pinging:
                self._pinging.add(ip)
                self._pool.submit(self._ping_ip, ip)
        with self._lock:
            names = flow_exes = None
            for exe, g in self._games.items():
                if exe in NOT_PLAYING_EXES or "launcher" in exe:
                    g["active"] = False
                elif exe in seen_active:
                    if not g["active"]:
                        g["started"] = time.time()  # (re)launched: give its login LOGIN_GRACE without restarts
                    g["active"] = True
                elif g["active"]:
                    if names is None:  # one process scan per tick, only when needed
                        names = self._running_names()
                        flow_exes = self._flow_exes() if self._handle is not None else None
                    # with flow capture: running is not enough, a client idling in its menu has no game flows
                    g["active"] = exe in names and (flow_exes is None or exe in flow_exes
                                                    or time.time() - g.get("started", 0) < LOGIN_GRACE)
        if new_ip or new_web:
            if not self._pending_since:  # the first new IP sets the deadline; more of the burst don't push it
                self._pending_since = time.time()
            self._dirty = True  # saved after the ipset is written: the disk write must not delay the bypass
    def _flow_exes(self) -> set[str]:
        """Exes with an open non-web flow right now (WinDivert flow capture only)."""
        with self._ev_lock:
            pids = set(self._open_flows.values())
        return {exe for exe in (self._proc(pid)[0] for pid in pids) if exe}
    def _running_names(self) -> set[str]:
        at, names = self._names
        if time.time() - at < NAMES_EVERY:
            return names
        try:
            names = {(p.info["name"] or "").lower() for p in psutil.process_iter(["name"])}
        except Exception:
            names = set()
        self._names = (time.time(), names)
        return names
    def _persist_settings(self) -> None:
        with self._persist_lock:
            with self._lock:
                data = {k: {"path": v["path"], "ips": sorted(v["ips"]),
                            "seen": {ip: int(v.get("seen", {}).get(ip, 0)) for ip in v["ips"]},
                            **({"sdr": True} if v.get("sdr") else {}),
                            **({"manual": True} if v.get("manual") else {}),
                            **({"web": sorted(self._game_web.get(k, ()))} if self._game_web.get(k) else {})}
                        for k, v in self._games.items()}
                web = sorted(self._web_nets)
            try:
                save_settings(games=data, games_web=web)
            except OSError as e:
                self._dirty = True  # settings.json занят: run loop повторит, данные не теряем
                self.log(f"gamewatch: настройки не сохранены: {e}")
    def _render_web(self) -> str:
        """ipset-exclude-games.txt: what the ipset profiles must not touch. Login/web nets of games are
        desynced by default (games_web_bypass): without it the «16 KB» block stalls the very servers that
        Wardogs' Epic login uses. ``games_web_bypass=false`` keeps them out of the bypass for the networks where
        the desync only breaks the game's own images (issue #17, Le Mans Ultimate). Servers of a game the user
        put out of the bypass (or of every game when capture is off) go here too, so the ipset-all ranges leave
        them alone."""
        with self._lock:
            global_web = bool(load_settings().get("games_web_bypass", True))
            nets = set() if global_web else set(self._web_nets)
            extra: set[str] = set()
            for exe, g in self._games.items():
                own = self._game_web.get(exe, set())
                web_bypass = (self._profiles.get(exe) or {}).get("web_bypass")
                if not self._capture or exe in self._excluded:
                    extra |= {ip for ip in g["ips"] if not dns_resolver(ip)}
                    # игра вне обхода: её сайты и вход тоже не десинхронизируем, иначе логин/картинки
                    # ломаются, хотя серверы игры обход не трогает
                    nets |= own
                elif web_bypass is False:  # профиль игры: «не трогать сайты этой игры»
                    nets |= own
                elif web_bypass is True and not global_web:  # профиль: обходить сайты именно этой игры
                    nets -= own
        return "\n".join(sorted(set(nets) | extra, key=_sort_key) or [PLACEHOLDER]) + "\n"
    @staticmethod
    def _write(name: str, text: str) -> None:
        paths.LISTS.mkdir(parents=True, exist_ok=True)
        f = paths.LISTS / name
        tmp = f.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        for i in range(50):  # winws reading the list blocks the swap for a moment (access denied): retry ~1 s
            try:
                os.replace(tmp, f)  # winws must never read a half-written list
                return
            except PermissionError:
                if i == 49:
                    raise
                time.sleep(0.02)
    def _render(self) -> str:
        with self._lock:
            live = [g for exe, g in self._games.items() if self._capture and exe not in self._excluded]
            ips = {ip for g in live for ip in g["ips"] if not dns_resolver(ip)} if live else set()
            sdr = any(g.get("sdr") for g in live)
        lines = sorted(_group(ips) | (set(VALVE_SDR_NETS) if sdr else set()), key=_sort_key)
        man = paths.DATA / "games_manual.txt"
        if man.exists():
            for ln in man.read_text(encoding="utf-8", errors="ignore").splitlines():
                ln = ln.strip()
                if ln and not ln.startswith("#") and ln not in lines:
                    lines.append(ln)
        if not lines:
            lines = [PLACEHOLDER]
        return "\n".join(lines) + "\n"
    def _flush(self) -> None:
        with self._flush_lock:
            web = self._render_web()
            if web != self._last_web:
                self._write("ipset-exclude-games.txt", web)
                self._last_web = web
            text = self._render()
            if text == self._last_written:
                return
            self._write("ipset-games.txt", text)
            self._last_written = text
            self._last_restart = time.time()
        if self._dirty:  # the ipset is out: now the lists can go to settings.json
            self._dirty = False
            self._persist_settings()
        try:
            self.on_change()
        except Exception as e:
            self.log(f"gamewatch: on_change error: {e}")
        self._schedule_rollback()
    def refresh_lists(self) -> None:
        """Пересчитать списки сразу, не дожидаясь тика: настройка «Обход сайтов игр» меняет
        ipset-exclude-games.txt, а winws перечитывает его сам."""
        self._refresh()
    def _resolve_known(self) -> None:
        nets = set()
        for host in KNOWN_WEB_HOSTS:
            try:
                for res in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM):
                    nets.add(str(res[4][0]).rsplit(".", 1)[0] + ".0/24")
            except OSError:
                pass
        self._resolve_profile_domains()
        # one try at start missed the base for weeks: at boot the network (or winws starting) may not be up yet
        for attempt in range(4):
            fetched, db = self._load_shared_db()
            self._apply_db(nets, db)
            if fetched or self._stop_ev.wait(120 * (attempt + 1)):
                break
    def _apply_db(self, nets: set[str], db: dict) -> None:
        nets = nets | set(db.get("web", []))
        with self._lock:
            new = nets - self._web_nets
            if len(self._web_nets) < MAX_WEB_NETS:
                self._web_nets |= new
            self._db_games = {exe.lower(): set(ips) for exe, ips in db.get("games", {}).items()}
            for exe, g in self._games.items():  # games already known here get the servers others have seen
                add = self._db_games.get(exe, set()) - g["ips"]
                if add and len(g["ips"]) < MAX_IPS_PER_GAME:  # the base never evicts what this PC saw
                    now = time.time()
                    for ip in list(add)[:MAX_IPS_PER_GAME - len(g["ips"])]:
                        new = self._add_ip(g, ip, now) or new
        if new:
            self._persist_settings()
            self._pending_since = time.time()
    @staticmethod
    def _shared_db() -> dict:
        """games-db.json from the repo; the last good copy when offline. Only valid public IPv4 entries pass."""
        return GameWatcher._load_shared_db()[1]
    @staticmethod
    def _load_shared_db() -> tuple[bool, dict]:
        """(fetched now, base): the base comes from the cache when the fetch failed."""
        from . import sharedb
        cache = paths.DATA / "games-db.json"
        db = sharedb.games_db()
        fetched = db is not None
        if db is not None:
            with contextlib.suppress(OSError):
                cache.write_text(json.dumps(db), encoding="utf-8")
        else:
            try:
                db = sharedb.clean_games_db(json.loads(cache.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                return fetched, {}
            if db is None:
                return fetched, {}
        db = sharedb.clean_games_db(db) or {"games": {}, "web": []}
        games = {exe: [ip for ip in ips if public_ipv4(ip)][:MAX_IPS_PER_GAME]
                 for exe, ips in db["games"].items()}
        web = [n for n in db["web"] if n.endswith(".0/24") and public_ipv4(n[:-3])]
        return fetched, {"games": games, "web": web[:MAX_WEB_NETS]}
    def run(self) -> None:
        self._pending_since = time.time()  # write ipset-exclude-games.txt with the known nets right away
        threading.Thread(target=self._resolve_known, daemon=True, name="GameWatchDNS").start()
        use_divert = self._open_divert()
        if use_divert:
            threading.Thread(target=self._recv_loop, daemon=True, name="GameWatchRecv").start()
            self.log("gamewatch: WinDivert flow capture active")
        else:
            self.log("gamewatch: fallback to psutil.net_connections (TCP/connected UDP only)")
        last_poll, last_open = 0.0, time.time()
        while not self._stop_ev.is_set():
            wait = min(self.interval, FAST_INTERVAL) if use_divert else self.interval
            if self._pending_since:  # a write held back by MIN_RESTART_GAP: come back exactly when it is due
                due = max(self._last_restart + MIN_RESTART_GAP, self._pending_since + DEBOUNCE)  # may be a backoff
                wait = min(wait, max(0.01, due - time.time()))
            if use_divert:
                self._wake.wait(wait)
                self._wake.clear()
            elif self._stop_ev.wait(wait):
                break
            if self._stop_ev.is_set():
                break
            try:
                use_divert = self._handle is not None
                if not use_divert and time.time() - last_open >= DIVERT_RETRY:  # failed at boot or died later
                    last_open = time.time()
                    if self._open_divert(quiet=True):
                        use_divert = True
                        threading.Thread(target=self._recv_loop, daemon=True, name="GameWatchRecv").start()
                        self.log("gamewatch: WinDivert flow capture active")
                if use_divert:
                    with self._ev_lock:
                        ev, self._events = self._events, []
                    if time.time() - last_poll >= PSUTIL_EVERY:
                        last_poll = time.time()
                        ev += self._poll_psutil()
                else:
                    ev = self._poll_psutil()
                self._process(ev)
                now = time.time()
                if now - self._last_expire > 3600:
                    self._last_expire = now
                    if self._expire(now):
                        self._pending_since = now
                        self._persist_settings()
                if now - self._last_seen_save > 1800:  # «last seen» of known servers: no write per packet
                    self._last_seen_save = now
                    self._persist_settings()
                if (self._pending_since and now - self._pending_since >= DEBOUNCE
                        and now - self._last_restart >= MIN_RESTART_GAP):
                    self._pending_since = None
                    try:
                        self._flush()
                    except Exception:
                        # list locked or disk error: retry, don't drop it, but back off (it retried every second)
                        self._flush_fails += 1
                        self._pending_since = now + min(300, 2 ** self._flush_fails)
                        raise
                    self._flush_fails = 0
                if self._dirty and not self._pending_since:
                    self._dirty = False
                    self._persist_settings()
            except Exception as e:
                self.log(f"gamewatch: loop error: {e}")
