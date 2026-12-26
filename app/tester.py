"""Probe targets through each strategy, score them, build the best mix."""
import bisect
import contextlib
import functools
import json
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import psutil
import requests
from requests.adapters import HTTPAdapter

from . import paths, strategies
from .runner import Runner
from .settings import load_settings, save_settings  # noqa: F401 (re-exported)

READ_BYTES = 32 * 1024  # DPI often freezes TLS sessions after ~16 KB
TIMEOUT = 4
ROUNDS = 2
KEEP_MARGIN = 2  # finals: a new strategy must beat the current one by MORE than this many passed probes
WARMUP = 1.5
FAST_FINALS = 3  # сколько стратегий быстрого прохода идёт в полную проверку (плюс микс и текущая)
FAST_TARGET_COUNT = 8  # 6-8 ключевых целей, по одной из группы профилей
INSTANT_LAUNCH_FAILURES = (0xC0000142, -1073741502)  # DLL init failed: разовый сбой запуска winws2
PROBE_LOCK = threading.RLock()  # BIND глобальный: фоновые проверки не должны перемешивать source IP


def _serialized(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        with PROBE_LOCK:
            return fn(*a, **kw)
    return wrapper
@dataclass
class Target:
    key: str
    url: str
    group: str | None = None  # fixed group (UDP targets); None = derive from lists
    @property
    def host(self) -> str:
        return re.sub(r"^[a-z]+://([^/:]+).*", r"\1", self.url)
    @property
    def is_stun(self) -> bool:
        return self.url.startswith("stun://")
    @property
    def is_speed(self) -> bool:
        return self.url.startswith("speed://")
from .vpn import VPN_RE  # noqa: E402  (vpn imports tester: держим импорт после классов, чтобы не было цикла)

BIND: str | None = None  # source IP of a physical adapter when testing around a full-tunnel VPN
class _SrcAdapter(HTTPAdapter):
    def __init__(self, src: str):
        self.src = src
        super().__init__()
    def init_poolmanager(self, *a, **kw):
        kw["source_address"] = (self.src, 0)
        return super().init_poolmanager(*a, **kw)
class _Enough(Exception):
    """Raised from the curl write callback once enough bytes arrived."""
class _Deadline(Exception):
    """Raised when the probe deadline expired: это провал, а не «достаточно байт»."""
def fetch(url: str, max_bytes: int, deadline: float, h3: bool = False) -> tuple[int, str, int]:
    """Download up to max_bytes; returns (status, final_url, bytes). Uses a Chrome TLS fingerprint
    (curl_cffi) when available: DPI and strategies react to the ClientHello, and browsers/Discord send
    Chrome's, not Python's. Raises on network failure."""
    t0 = time.perf_counter()
    try:
        from curl_cffi import requests as cr
    except ImportError:
        cr = None
    if cr is not None:
        # Non-streaming request with callbacks: curl_cffi's stream=True leaked a thread + handles per request
        # (added up in the 24/7 health checks); a raw Curl handle lost curl_cffi's request setup and fared worse
        # against DPI. Raising from the content callback is the only way to stop a transfer early.
        # An early stop means a big real page (status 200, original URL); ISP stub pages (451 / redirect to a
        # warning site) are small, finish normally and keep their real status and final URL.
        got, status, final = 0, 200, url
        def on_data(data: bytes) -> None:
            nonlocal got
            got += len(data)
            if time.perf_counter() - t0 > deadline:
                raise _Deadline
            if got >= max_bytes:
                raise _Enough
        kw: dict[str, Any] = {"interface": BIND} if BIND else {}
        if h3:  # QUIC (UDP 443): browsers use it for YouTube/Google, and strategies have separate UDP profiles
            kw["http_version"] = "v3only"
        with cr.Session(impersonate="chrome") as sess:
            try:
                r = sess.get(url, timeout=(TIMEOUT, TIMEOUT + deadline), proxies={}, content_callback=on_data, **kw)
                status, final = r.status_code, str(r.url)
            except _Deadline:
                raise
            except _Enough:
                pass
            except Exception:  # noqa: BLE001
                # a timeout/reset mid-body is the classic DPI freeze after ~16 KB: a failure, not a pass
                raise
        return status, final, got
    with _get(url, timeout=TIMEOUT, stream=True, proxies={"http": None, "https": None},
              headers={"User-Agent": "Mozilla/5.0"}) as r:
        got = 0
        for chunk in r.iter_content(1 << 14):
            got += len(chunk)
            if time.perf_counter() - t0 > deadline:
                raise _Deadline
            if got >= max_bytes:
                break
        return r.status_code, r.url, got
def _get(url: str, **kw):
    """requests.get that leaves through BIND's adapter when set (Windows strong-host routing)."""
    s = requests.Session()
    if BIND:
        s.mount("https://", _SrcAdapter(BIND))
        s.mount("http://", _SrcAdapter(BIND))
    return s.get(url, **kw)
def egress_ip() -> str | None:
    """Local IPv4 used for internet traffic (cheap: one UDP socket, no packets sent). Changes when the network does."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 53))
            return s.getsockname()[0]
    except OSError:
        return None
def egress_adapter() -> str | None:
    """Name of the adapter that carries traffic to the internet."""
    ip = egress_ip()
    if not ip:  # no network / no route
        return None
    return next((n for n, addrs in psutil.net_if_addrs().items() if any(a.address == ip for a in addrs)), None)
def vpn_active() -> str | None:
    a = egress_adapter()
    if a and VPN_RE.search(a):
        return a
    # Адаптер может называться никак не по-впновски (Meta, tun, свой драйвер), а VPN-клиент
    # (sing-box, clash, mihomo, ...) при этом держит туннель. Различаем это по процессу и маршрутам:
    # процесс есть, а выход в интернет идёт не через физический default route.
    from . import vpn as vpnmod
    procs = vpnmod.running_vpn_procs()
    if not procs:
        return None
    ip, phys = egress_ip(), vpnmod.physical_default_ip()
    if ip and phys and ip != phys:
        return procs[0]
    return None
# used when upstream renames or drops utils/targets.txt: the pick and the checks must not crash
FALLBACK_TARGETS = """
DiscordMain = "https://discord.com"
DiscordGateway = "https://gateway.discord.gg"
DiscordCDN = "https://cdn.discordapp.com"
YouTubeWeb = "https://www.youtube.com"
YouTubeImage = "https://i.ytimg.com"
YouTubeVideoRedirect = "https://redirector.googlevideo.com"
"""
def load_targets(engine: str = "zapret1") -> list[Target]:
    from . import engine as enginemod
    f = enginemod.targets_file(engine)
    if f is not None:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            text = FALLBACK_TARGETS
    else:
        text = FALLBACK_TARGETS
    def _parse(body: str) -> list[Target]:
        out = []
        for line in body.splitlines():
            m = re.match(r'\s*(\w+)\s*=\s*"(https?://[^"]+)"', line)
            if m:
                out.append(Target(*m.groups()))
        return out
    # Пустой или битый targets.txt (обновление Flowseal поменяло формат) не должен оставлять подбор
    # без Discord/YouTube: берём встроенный список, а не только побочные проверки ниже.
    out = _parse(text) or _parse(FALLBACK_TARGETS)
    # collateral checks: hosts in ipset ranges (Fastly) that work without bypass. A strategy that breaks them
    # (e.g. game launchers on Fastly/Cloudflare) loses points instead of silently winning the ipset group.
    out += [Target("FastlyPyPI", "https://pypi.org"), Target("FastlyPython", "https://www.python.org"),
            Target("GitHub", "https://github.com")]  # also needed for our own updates
    out += STUN_TARGETS
    out += _quic_targets()
    out.append(Target("YouTubeSpeed", "speed://youtube", "tcp:443:list-google"))
    out.append(Target("YouTubeVideo", "ytcdn://", "tcp:443:list-google"))  # the video cache server itself
    if load_settings().get("telegram"):
        out += TELEGRAM_TARGETS
    return out
# Telegram is checked even when its bypass option is off: people expect a separate answer for it, and the web
# front and the app differ (the app talks MTProto to the data centres). Two chips, so «веб» never hides «приложение».
# TCP probes go to the data centres themselves, so their failure is an IP-level block, not a DNS one.
# IPv4s are from Pyrogram's DC list (Telegram publishes only CIDR ranges, not per-DC addresses).
TELEGRAM_TARGETS = [
    Target("TelegramWeb", "https://web.telegram.org"),
    Target("TelegramDC2", "tcp://149.154.167.50:443"),
    Target("TelegramDC4", "tcp://149.154.167.91:443"),
]
# WebSocket-канал, которым ходит отдельный MTProto-прокси (tg-ws-proxy): если дата-центры закрыты, а он живой,
# человеку нужен не VPN, а такой прокси. Отдельно от плашек: проверяется только когда приложение не работает.
TELEGRAM_WS = [
    Target("TelegramWS1", "tcp://kws1.web.telegram.org:443"),
    Target("TelegramWS2", "tcp://kws2.web.telegram.org:443"),
]
STUN_TARGETS = [
    Target("STUN_Google19302", "stun://stun.l.google.com:19302",
           "udp:19294-19344,50000-50100:discord,stun"),  # = the voice profile's group, else never tuned
    Target("STUN_Cloudflare3478", "stun://stun.cloudflare.com:3478", "udp:other"),
]
def probe_stun(t: Target, timeout: float = 2.0, tries: int = 2) -> float | None:
    """RFC5389 Binding Request over UDP; RTT seconds or None."""
    import os
    import struct
    host, _, port = t.url[len("stun://"):].partition(":")
    for _ in range(tries):
        tid = os.urandom(12)
        req = struct.pack("!HHI", 0x0001, 0, 0x2112A442) + tid
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                if BIND:
                    s.bind((BIND, 0))
                s.settimeout(timeout)
                addr = (socket.gethostbyname(host), int(port))
                t0 = time.perf_counter()
                s.sendto(req, addr)
                while (left := timeout - (time.perf_counter() - t0)) > 0:
                    s.settimeout(left)
                    data, _a = s.recvfrom(2048)
                    if len(data) >= 20:
                        typ, _ln, cookie = struct.unpack("!HHI", data[:8])
                        if typ == 0x0101 and cookie == 0x2112A442 and data[8:20] == tid:
                            return time.perf_counter() - t0
        except OSError:
            pass
    return None
_domains_cache: dict[str, tuple[tuple, set[str]]] = {}
def _domains(name: str) -> set[str]:
    """Hosts of a list file, cached until the file changes: подбор читает одни и те же 4 файла на каждый target."""
    p = paths.LISTS / name
    if not p.exists():  # before the first sync_lists(): fall back to the upstream copy
        p = paths.VENDOR / "lists" / name
    try:
        key = (str(p), p.stat().st_mtime_ns)
        cached = _domains_cache.get(name)
        if cached and cached[0] == key:
            return cached[1]
        ds = {ln.strip() for ln in p.read_text(encoding="utf-8").splitlines()
              if ln.strip() and not ln.startswith("#")}
    except OSError:
        return set()
    _domains_cache[name] = (key, ds)
    return ds
def target_group(t: Target) -> str:
    """Profile group that handles this target's host."""
    if t.group:
        return t.group
    def hit(ds):
        return any(t.host == d or t.host.endswith("." + d) for d in ds)
    if hit(_domains("list-google.txt")):
        return "tcp:443:list-google"
    if hit(_domains("list-general.txt") | _domains("list-general-user.txt")):
        return "tcp:80,443:list-general"
    # the --hostlist-auto profile is the last one (strategies.argv): a host in ipset-all is handled by the ipset
    # profile first, any other one by the auto profile, which copies the general profile's options
    # Telegram-адреса идут не через list-general, а через ipset-профили: туда же добавлен ipset-telegram.
    if (_in_ipset_all(t.host)
            or (t.key.startswith("Telegram") and _in_ipset_all(t.host, "ipset-telegram.txt"))
            or not load_settings().get("auto_hostlist", True)):  # unresolved: as before
        return "tcp:80,443,8443:ipset-all"
    return "tcp:80,443:list-general"
_ipset_cache: tuple[tuple[str, int], list[int], list[int]] = (("", 0), [], [])  # (path, mtime), диапазоны, концы
def _in_ipset_all(host: str, name: str = "ipset-all.txt") -> bool | None:
    """Whether host's IPv4 falls in ipset-all.txt (or another ipset); None if it can't be resolved.

    Интервалы слиты и отсортированы: в ipset-all 26 тыс. строк, и линейный перебор на каждый адрес занимал
    больше времени, чем сам подбор."""
    import ipaddress
    global _ipset_cache
    try:
        ip = int(ipaddress.IPv4Address(socket.gethostbyname(host)))
        f = paths.LISTS / name
        key = (str(f), f.stat().st_mtime_ns)
        if _ipset_cache[0] != key:
            spans = []
            for ln in f.read_text(encoding="utf-8", errors="ignore").split():
                try:
                    n = ipaddress.ip_network(ln, strict=False)
                except ValueError:
                    continue
                if n.version == 4:
                    spans.append((int(n.network_address), int(n.broadcast_address)))
            spans.sort()
            merged: list[list[int]] = []
            for lo, hi in spans:
                if merged and lo <= merged[-1][1] + 1:  # соседние и пересекающиеся диапазоны, один интервал
                    merged[-1][1] = max(merged[-1][1], hi)
                else:
                    merged.append([lo, hi])
            _ipset_cache = (key, [a for a, _ in merged], [b for _, b in merged])
    except (OSError, ValueError):
        return None
    i = bisect.bisect_right(_ipset_cache[1], ip) - 1
    return i >= 0 and ip <= _ipset_cache[2][i]
BLOCK_PAGE = re.compile(r"warning\.rt\.ru|blocked|zapret-info|rkn\.gov|eais", re.I)
SPEED_MIN = 250 * 1024    # B/s below which YouTube counts as throttled
SPEED_BYTES = 1536 * 1024
SPEED_BYTES_LIGHT = 320 * 1024  # hourly background sample: enough to spot throttling, ~8 MB/day
def probe_speed(t: Target) -> float | None:
    """Download the ~1 MB YouTube front page completely: catches DPI that freezes a session after the
    first kilobytes. Seconds taken, None if it stalls or is slower than SPEED_MIN."""
    light = t.url.endswith("?light")
    limit, need = (SPEED_BYTES_LIGHT, 160 * 1024) if light else (SPEED_BYTES, 400 * 1024)
    t0 = time.perf_counter()
    try:
        _, _, got = fetch("https://www.youtube.com/", limit, 10)
    except Exception:  # noqa: BLE001
        return None
    dt = time.perf_counter() - t0
    return dt if got >= need and got / dt >= SPEED_MIN else None
_CDN_NODE: str | None = None  # this network's YouTube video cache, e.g. "comstar-bka2" (asked once)
def probe_video_cdn() -> float | None:
    """The server videos actually stream from (rrN---<node>.googlevideo.com, often a cache at the ISP): ISPs
    slow YouTube down on these hosts, not on www.youtube.com. Seconds for /generate_204, None on failure."""
    global _CDN_NODE
    t0 = time.perf_counter()
    try:
        if not _CDN_NODE:
            from curl_cffi import requests as cr
            kw: dict[str, Any] = {"interface": BIND} if BIND else {}
            text = cr.get("https://redirector.googlevideo.com/report_mapping?di=no", impersonate="chrome",
                          timeout=TIMEOUT * 2, **kw).text  # "<your ip> => node (net)": the IP is not kept
            m = re.search(r"=>\s*([a-z0-9-]+)", text)
            if not m:
                return None
            _CDN_NODE = m.group(1)
        status, _, _ = fetch(f"https://rr1---{_CDN_NODE}.googlevideo.com/generate_204", 1024, TIMEOUT * 2)
    except Exception:  # noqa: BLE001
        _CDN_NODE = None  # another network may map to another cache: ask again next time
        return None
    return time.perf_counter() - t0 if status == 204 else None
def probe_tcp(t: Target) -> float | None:
    host, port = t.url[6:].rsplit(":", 1)
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, int(port)), timeout=TIMEOUT,
                                      source_address=(BIND, 0) if BIND else None):
            return time.perf_counter() - t0
    except OSError:
        return None
def _quic_targets() -> list["Target"]:
    """HTTP/3 probes, scored for the UDP:443 profile that handles the host (hostlist vs ipset)."""
    try:
        import importlib.util
        if not importlib.util.find_spec("curl_cffi"):
            return []
    except Exception:  # noqa: BLE001
        return []
    gen = _domains("list-general.txt") | _domains("list-general-user.txt")
    out = []
    for key, host in (("YouTubeQUIC", "www.youtube.com"), ("DiscordQUIC", "discord.com")):
        listed = any(host == d or host.endswith("." + d) for d in gen)
        out.append(Target(key, f"h3://{host}/", "udp:443:list-general" if listed else "udp:443:ipset-all"))
    return out
def probe(t: Target) -> float | None:
    """Seconds to read READ_BYTES (or full body), None on failure."""
    if t.is_stun:
        return probe_stun(t)
    if t.url == "ytcdn://":
        return probe_video_cdn()
    if t.is_speed:
        return probe_speed(t)
    if t.url.startswith("tcp://"):
        return probe_tcp(t)
    t0 = time.perf_counter()
    h3 = t.url.startswith("h3://")
    url = "https://" + t.url[5:] if h3 else t.url
    try:
        status, final, _ = fetch(url, READ_BYTES, TIMEOUT * 2, h3=h3)
    except Exception:  # noqa: BLE001  (requests / curl_cffi network errors)
        return None
    if status == 451 or BLOCK_PAGE.search(final):  # ISP stub page
        return None
    return time.perf_counter() - t0
@_serialized
def probe_all(targets: list[Target]) -> dict[str, float | None]:
    with ThreadPoolExecutor(max(1, min(len(targets), 24))) as ex:  # all at once: wall time = slowest probe
        return dict(zip((t.key for t in targets), ex.map(probe, targets)))
def score(res: dict[str, float | None]) -> tuple[int, float]:
    ok = [v for v in res.values() if v is not None]
    return len(ok), -(sum(ok) / len(ok) if ok else 99)
def test_strategy(runner: Runner, s: strategies.StrategyLike, targets, warmup: float = WARMUP) -> dict | None:
    """Run a candidate behind the bypass and probe the targets.

    Проверяем ровно ту конфигурацию, которая потом пойдёт в работу: игровые флаги, авто-хостлист и
    адреса выключенных игр (skip) берутся из настроек, как их передаёт окно при обычном запуске. Раньше
    подбор запускал стратегию без них, и выигравшая комбинация могла вести себя иначе после включения."""
    cfg = load_settings()
    game_tcp, game_udp = bool(cfg.get("game_tcp")), bool(cfg.get("game_udp"))
    skip = {ip for ips in (cfg.get("nocapture") or {}).values()
            if isinstance(ips, (list, tuple, set)) for ip in ips if isinstance(ip, str)}
    try:
        for attempt in range(2):
            try:
                runner.start(s, game_tcp, game_udp, cfg.get("auto_hostlist", True), skip)  # test what will run
            except Exception:  # noqa: BLE001 (one broken mix/strategy must not abort the whole pick)
                return None
            time.sleep(warmup)
            if runner.running:
                break
            # 0xC0000142 (DLL initialization failed) у winws2 бывает разовым: один повтор, а не потеря
            # стратегии из-за случайного сбоя. Другие коды и второй такой же сбой не повторяем.
            code = getattr(runner, "exit_code", lambda: None)()
            if attempt == 0 and code in INSTANT_LAUNCH_FAILURES:
                continue
            return None
        res = probe_all(targets)
        return res if runner.running else None  # winws died during probing
    finally:
        runner.stop()
# service -> probes; a service counts as working when most of its probes pass (single probes through DPI are noisy)
QUICK = {"Discord": ("DiscordMain", "DiscordGateway", "DiscordCDN"),
         "YouTube": ("YouTubeWeb", "YouTubeImage", "YouTubeVideoRedirect", "YouTubeVideo"),
         "Скорость YouTube": ("YouTubeSpeed", "YouTubeSpeedLight"), "Голос Discord": ("STUN_Google19302",),
         "Telegram (веб)": ("TelegramWeb",),
         "Telegram (приложение)": ("TelegramDC2", "TelegramDC4")}
_CUSTOM_URL = re.compile(r"^(?:https?://\S+|(?:tcp|stun)://[^\s/:]+:(\d{1,5}))$")


def valid_target(url: str) -> bool:
    """Адрес своей проверки: http(s)://…, tcp://host:port или stun://host:port (порт 1..65535)."""
    m = _CUSTOM_URL.match((url or "").strip())
    if not m:
        return False
    port = m.group(1)
    return port is None or 1 <= int(port) <= 65535


def checks_config() -> tuple[list[str], list[tuple[str, Target]]]:
    """(скрытые встроенные проверки, свои адреса) из настроек. Битые записи молча отбрасываются:
    их мог оставить старый формат или ручная правка settings.json."""
    from .settings import load_settings
    c = load_settings().get("checks")
    if not isinstance(c, dict):
        return [], []
    hidden = {str(x) for x in (c.get("hidden") or []) if isinstance(x, str)}
    hidden = [x for x in hidden if x in QUICK]
    custom, seen = [], set()
    items = c.get("custom")
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:60]
        url = str(item.get("url") or "").strip()
        if not name or name in seen or name in QUICK or not valid_target(url):
            continue
        seen.add(name)
        custom.append((name, Target(f"custom:{name}", url)))
    return hidden, custom


def quick_check(light: bool = False, speed: bool = False) -> dict[str, bool]:
    """Check key services through the currently running bypass (does not touch winws).
    light=True skips the ~1 MB YouTube speed test (periodic background checks: ~144 MB/day otherwise).
    speed=True adds a short 320 KB sample instead: an hourly check that catches throttling.
    Свои адреса и скрытые встроенные проверки берутся из настроек (карточка «Проверки» в «Настройках»)."""
    global BIND
    with PROBE_LOCK:
        old = BIND
        try:
            return _quick_check(light, speed)
        finally:
            BIND = old


def _quick_check(light: bool = False, speed: bool = False) -> dict[str, bool]:
    global BIND
    from . import vpn as vpnmod
    if egress_ip() is None:
        return {}  # offline (cable out, VPN reconnecting): not the bypass's fault
    BIND = vpnmod.bind_ip() if vpn_active() else None  # check the direct path, not the VPN
    if BIND is None and vpn_active():
        return {}  # full tunnel with a kill switch: the bypass isn't on the path, failures would be false alarms
    hidden, custom = checks_config()
    keys = {k for name, ks in QUICK.items() if name not in hidden for k in ks}
    ts = [t for t in load_targets() if t.key in keys and not (light and t.is_speed)]
    have = {t.key for t in ts}
    tg_hidden = {k for name, ks in QUICK.items() if name in hidden for k in ks}
    # its own answer, even with the option off (unless the user hid it in «Проверки»)
    ts += [t for t in TELEGRAM_TARGETS if t.key not in have and t.key not in tg_hidden]
    ts += [t for _name, t in custom if t.key not in have]
    if light and speed and "Скорость YouTube" not in hidden:  # скрытую проверку не гоняем даже фоном
        ts.append(Target("YouTubeSpeedLight", "speed://youtube?light", "tcp:443:list-google"))
    res = probe_all(ts)
    retry = [t for t in ts if res.get(t.key) is None and not t.is_speed]  # speed probes are slow and costly
    if retry:  # single probes through DPI are noisy: confirm failures once
        time.sleep(3)
        res.update({k: v for k, v in probe_all(retry).items() if v is not None})
    out = {}
    for name, ks in QUICK.items():
        if name in hidden:
            continue
        got = [res[k] is not None for k in ks if k in res]
        if got:
            out[name] = sum(got) * 2 > len(got) or (len(got) == 1 and got[0])
    for name, t in custom:  # свой адрес: одна проверка, но с повтором выше; ключ с префиксом, чтобы не
        out[name] = res.get(t.key) is not None  # перекрыть встроенную плашку с тем же именем
    return out
def telegram_ws_alive() -> bool | None:
    """Отвечает ли WebSocket-канал Telegram (kws*): True, если хоть один ответил, False, если ни один,
    None, если проверка вообще не запустилась (нет сокетов)."""
    try:
        res = probe_all(TELEGRAM_WS)
    except Exception:  # noqa: BLE001 (нет сети/сокетов: вердикта нет)
        return None
    if not res:
        return None
    return any(v is not None for v in res.values())


def telegram_hint(app: bool | None, web: bool | None, ws: bool | None) -> str | None:
    """Что сказать, когда приложение Telegram не подключается. None, если с ним всё в порядке."""
    if app is not False:
        return None
    if ws:
        return ("Telegram: приложение не подключается к серверам, но WebSocket-канал Telegram (kws*) отвечает. "
                "Похоже на блокировку по IP: обход тут не поможет, поможет отдельный MTProto-прокси вроде "
                "tg-ws-proxy, трогать VPN не обязательно.")
    if ws is False:
        return ("Telegram: приложение не подключается, и WebSocket-канал Telegram тоже закрыт. Обход тут не "
                "поможет: нужен VPN.")
    if web is False:
        return "Telegram: не отвечают ни сайт, ни серверы. Похоже на блокировку по IP: нужен прокси или VPN."
    return ("Telegram: сайт открывается, а приложение не подключается к серверам. Похоже на блокировку "
            "по IP: стратегия обхода тут не поможет, нужен прокси или VPN.")


_blocked: str | None = None  # why the last pick did not start: "dns" when the provider forges DNS answers


def blocked_reason() -> str | None:
    """Причина, по которой последний подбор даже не начинался (окно показывает её вместо «не помог»)."""
    return _blocked


_FAST_PRIORITY = {
    "DiscordMain": 0, "YouTubeWeb": 1, "TelegramWeb": 2, "TelegramDC2": 3,
    "STUN_Google19302": 4, "YouTubeQUIC": 5, "DiscordQUIC": 6, "STUN_Cloudflare3478": 7,
    "GitHub": 8, "FastlyPyPI": 9,
}


def fast_targets(targets: list[Target]) -> list[Target]:
    """6-8 ключевых целей для быстрого прохода: по одной из каждой группы и без скорости/видео.

    Группа - это профиль, который обслуживает цель. Если в неё входят только скорость/видео, группа
    в быстрый проход не попадает: их всё равно проверяют на полном этапе у финалистов."""
    by_group: dict[str, Target] = {}
    for t in targets:
        if t.is_speed or t.url == "ytcdn://":
            continue
        try:
            group = target_group(t)
        except Exception:  # noqa: BLE001 (битый список не должен срывать подбор)
            group = t.group or t.key
        old = by_group.get(group)
        if old is None or _FAST_PRIORITY.get(t.key, 50) < _FAST_PRIORITY.get(old.key, 50):
            by_group[group] = t
    picked = sorted(by_group.values(), key=lambda t: (_FAST_PRIORITY.get(t.key, 50), t.key))
    return picked[:FAST_TARGET_COUNT]


def _pick_counts(runs: list[dict], targets: list[Target]) -> dict[str, int]:
    """Сколько проверок прошло, отдельно по обходимым целям и Telegram (его IP режется, VPN не поможет)."""
    tg = {t.key for t in targets if t.key.startswith("Telegram")}
    out = {"passed": 0, "total": 0, "bypass_passed": 0, "bypass_total": 0,
           "telegram_passed": 0, "telegram_total": 0}
    for r in runs:
        for t in targets:
            if t.key not in r:
                continue
            ok = r[t.key] is not None
            out["total"] += 1
            out["passed"] += ok
            if t.key in tg:
                out["telegram_total"] += 1
                out["telegram_passed"] += ok
            else:
                out["bypass_total"] += 1
                out["bypass_passed"] += ok
    return out


@_serialized
def auto_pick(log=print, stop=lambda: False, ignore_dns: bool = False,
              engine: str | None = None) -> dict:
    """Test every strategy, mix the best profile per group, save to data/settings.json.

    ignore_dns: пользователь сам решил подбирать на подменённом DNS (результат будет случайным)."""
    global BIND, _blocked
    from . import engine as enginemod
    eng = enginemod.normalize(engine or load_settings().get("engine"))
    _blocked = None
    if not ignore_dns:  # на подменённом DNS проверки врут: подбор выбрал бы случайную стратегию
        try:
            from .diag import dns_poisoned
            verdict = dns_poisoned()
        except Exception:  # noqa: BLE001 (диагностика не должна ломать подбор)
            verdict = None
        if verdict is None:
            log("DNS: проверить подмену не удалось (DoH недоступен), подбор может быть неточным")
        elif not verdict:
            log("DNS: подмены нет, подбор идёт с текущими настройками")
        # только то, что подбор и проверяет: подмена rutracker.org стратегию не портит
        bad = [d for d in (verdict or []) if d in ("discord.com", "www.youtube.com", "youtube.com")]
        if bad:
            _blocked = "dns"
            log("Подбор отменён: провайдер подменяет DNS (" + ", ".join(bad) + "). Сначала почините DNS, иначе "
                "проверки врут и подбор выберет случайную стратегию. Подобрать без этого можно, но результат "
                "будет случайным.")
            return {}
    auto = paths.LISTS / "list-auto.txt"
    try:
        before = auto.read_bytes()
    except OSError:
        before = None
    try:
        return _auto_pick(log, stop, eng)
    finally:
        BIND = None  # the VPN bypass address must not stick to later probes (diagnostics after the VPN is off)
        if before is not None:  # failures under a bad candidate must not desync those sites for good
            with contextlib.suppress(OSError):
                auto.write_bytes(before)
def _auto_pick(log, stop, engine: str = "zapret1") -> dict:
    from . import engine as enginemod
    if engine == enginemod.ZAPRET1:
        paths.sync_lists()
    else:
        from . import engine2
        root = engine2.root()
        if root is not None:
            # 2.x: группы целей считаются по спискам 2.0.0 (list-general/ipset-all/ipset-telegram), а не
            # по старым из data/lists или 1.x. Runner синхронизирует их же перед каждым запуском.
            paths.sync_lists(root / "lists")
    runner, targets = Runner(engine), load_targets(engine)
    all_s: list[Any] = enginemod.strategies_for(engine)
    groups = {t.key: target_group(t) for t in targets}
    global BIND
    BIND = None
    if vpn := vpn_active():
        from . import vpn as vpnmod
        BIND = vpnmod.bind_ip()
        if not BIND:
            log(f"Включён VPN «{vpn}», а обойти его для проверки не удалось. "
                "Отключите VPN или настройте раздельное туннелирование.")
            return {}
        log(f"Включён VPN «{vpn}», проверяю мимо него, через адаптер {BIND}.")
    results: dict[str, Any] = {"_baseline": probe_all(targets)}
    n = len(targets)
    base_ok = score(results["_baseline"])[0]
    log(f"Без обхода доступно: {base_ok} из {n}")
    if base_ok == 0:
        log("Похоже, интернета нет, подбор отменён.")
        return {}
    current = load_settings().get("strategy")
    if current and base_ok >= n - 2:
        # DPI is barely active right now (often at night): every strategy passes, so a pick would be noise
        log(f"Сейчас почти ничего не блокируется ({base_ok} из {n} без обхода), сравнивать стратегии не на чем. "
            "Текущая стратегия сохранена; подберите заново днём, если что-то перестанет работать.")
        return current
    fast = fast_targets(targets)
    if not fast:  # в целях только скорость/видео (свои проверки): быстрому проходу нечего брать
        fast = targets[:FAST_TARGET_COUNT]
    fast_keys = {t.key for t in fast}
    nf = len(fast)
    log(f"Быстрый проход: {nf} ключевых целей, {len(all_s)} стратегий")
    for i, s in enumerate(all_s, 1):
        if stop():
            return {}  # «подбор отменён» пишет окно: иначе строка дублировалась
        r = test_strategy(runner, s, fast)
        results[s.name] = r
        log(f"[{i}/{len(all_s)}] {s.name}: " + ("не запустилась" if r is None else f"{score(r)[0]} из {nf}"))
    tested = {s.name: s for s in all_s if results[s.name]}
    if not tested:
        log("Ни одна стратегия не запустилась (WinDivert/антивирус?). Откройте «Диагностику».")
        return {}
    best = max(tested.values(), key=lambda s: score(results[s.name]))
    picks = {}
    mixed = None
    for g in sorted(set(groups.values())):
        # В быстром проходе по одной цели на группу: сравниваем только её. Остальные цели группы
        # проверяются на полном этапе у финалистов и отсеивают случайную замену.
        keys = [k for k, v in groups.items() if v == g and k in fast_keys]
        if not keys:
            continue
        winner = max(tested.values(), key=lambda s: score({k: results[s.name][k] for k in keys}))
        w_ok = score({k: results[winner.name][k] for k in keys})[0]
        b_ok = score({k: results[best.name][k] for k in keys})[0]
        if w_ok > b_ok:  # single runs are noisy: swap a profile only for a real gain on that group
            picks[g] = winner.name
    if picks and (engine == enginemod.ZAPRET1 or load_settings().get("mix_flowseal2", True)):
        if engine == enginemod.ZAPRET1:
            mixed = strategies.mix("mix", {g: tested[n] for g, n in picks.items()}, best)
        else:
            from . import strategies2
            try:
                mixed = strategies2.mix("mix", {g: tested[n] for g, n in picks.items()}, best)
            except ValueError as e:  # разные определения blob/lua-init у выбранных профилей
                log(f"Комбинация 2.0.0 не собрана: {e}")
    # single runs are noisy: полный набор целей и несколько прогонов только для 3-5 финалистов
    ranked = sorted(tested.values(), key=lambda s: score(results[s.name]), reverse=True)
    finalists = ranked[:FAST_FINALS] + ([mixed] if mixed else [])
    cur_s = None
    if current and isinstance(current, dict):  # working strategy competes too: switching costs, it must be beaten
        by = {s.name: s for s in all_s}
        base_cur = by.get(current.get("base"))
        if base_cur is not None:  # otherwise the strategy vanished after a zapret update
            raw_picks = current.get("picks")
            # исчезнувший после обновления профиль просто не берём: текущая стратегия всё равно должна
            # участвовать в финале, иначе подбор меняет её без сравнения
            cur_picks = {g: by[x] for g, x in raw_picks.items() if x in by} if isinstance(raw_picks, dict) else {}
            if engine == enginemod.ZAPRET1:
                cur_s = strategies.mix("current", cur_picks, base_cur)
            else:
                from . import strategies2
                try:
                    cur_s = strategies2.mix("current", cur_picks, base_cur)
                except ValueError as e:
                    log(f"Текущая комбинация 2.0.0 не собрана: {e}")
            if cur_s:
                finalists.append(cur_s)
    totals = {}
    candidates: list[dict] = []
    log("Финальная проверка лучших вариантов…")
    for s in finalists:
        if stop():
            return {}  # «подбор отменён» пишет окно: иначе строка дублировалась
        runs = [r for r in (test_strategy(runner, s, targets) for _ in range(ROUNDS)) if r]
        totals[s.name] = (sum(score(r)[0] for r in runs), sum(score(r)[1] for r in runs))
        results[f"final:{s.name}"] = runs
        label = {"mix": "комбинация", "current": "текущая"}.get(s.name, s.name)
        c = _pick_counts(runs, targets)
        tg = f", Telegram: {c['telegram_passed']} из {c['telegram_total']}" if c["telegram_total"] else ""
        log(f"  {label}: {c['bypass_passed']} из {c['bypass_total']} обходимых{tg}")
        candidates.append({"name": s.name, "label": label, "bypass": c["bypass_passed"],
                           "bypass_total": c["bypass_total"], "telegram": c["telegram_passed"],
                           "telegram_total": c["telegram_total"], "runs": len(runs)})
    win = max(totals, key=lambda k: totals[k][0])
    margin_note = ""
    if cur_s and win != "current" and totals[win][0] - totals["current"][0] <= KEEP_MARGIN:
        log(f"Новые варианты не лучше текущей стратегии заметно (не больше чем на {KEEP_MARGIN}), оставляю текущую.")
        margin_note = (f"новые варианты не лучше текущей заметно (разница не больше {KEEP_MARGIN} проверок)")
        win = "current"
    if totals[win][0] <= 0:
        # Все финальные прогоны провалились (сеть пропала, WinDivert не дал запуститься): не записываем
        # победителя с нулём успехов и не подменяем им рабочую стратегию.
        log("Ни один финальный вариант не прошёл проверки (0 успехов), выбор не изменён.")
        return {}
    if win != "current" and totals[win][0] <= base_ok * ROUNDS:
        log("Ни одна стратегия не улучшила доступ, выбор не изменён.")
        return {}
    if win == "current" and current:
        choice: dict = current
    else:
        choice = ({"base": best.name, "picks": picks}
                  if win == "mix" else {"base": win, "picks": {}})
    paths.DATA.mkdir(exist_ok=True)
    (paths.DATA / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    win_runs = results[f"final:{win}"]
    counts = _pick_counts(win_runs, targets)
    before_counts = _pick_counts(results["final:current"], targets) if cur_s else None
    services = _services(win_runs)
    tg_app = services.get("Telegram (приложение)")
    winner_row = next((r for r in candidates if r["name"] == win), None)
    if winner_row is None:  # победитель всегда есть среди финалистов; защита для типов/будущих правок
        winner_row = {"name": win, "label": win, "bypass": 0, "bypass_total": 0,
                      "telegram": 0, "telegram_total": 0, "runs": 0}
    rivals = [r for r in candidates if r["name"] != win]
    rival_txt = ""
    if rivals:
        close = max(rivals, key=lambda r: (r["bypass"], -r["bypass_total"]))
        rival_txt = f"; ближайший вариант {close['label']} — {close['bypass']} из {close['bypass_total']}"
    if win == "current":
        why = margin_note or "текущая стратегия на полной проверке оказалась не хуже новых"
    elif win == "mix":
        names = [best.name] + [n for n in dict.fromkeys(picks.values()) if n != best.name]
        why = ("комбинация собрана из лучших профилей групп: " + " + ".join(names) +
               f"; на полной проверке {winner_row['bypass']} из {winner_row['bypass_total']} обходимых" +
               rival_txt)
    else:
        why = (f"{win}: на полной проверке {winner_row['bypass']} из {winner_row['bypass_total']} обходимых" +
               rival_txt)
    not_started = [{"name": s.name, "why": "не запустилась"} for s in all_s if results.get(s.name) is None]
    fast_dropped = [{"name": s.name, "why": f"быстрый проход: {score(results[s.name])[0]} из {nf}"}
                    for s in ranked[FAST_FINALS:]]
    history_entry = {"time": time.time(), "engine": engine, "choice": choice,
                     "label": ("комбинация" if win == "mix" else
                               "текущая" if win == "current" else choice["base"]),
                     "why": why, "candidates": candidates, "telegram": {
                         "passed": counts["telegram_passed"], "total": counts["telegram_total"],
                         "needs_vpn": tg_app is False},
                     "rejected": not_started + fast_dropped, "runs": len(win_runs)}
    old_history = load_settings().get("pick_history")
    history = old_history if isinstance(old_history, list) else []
    history = [e for e in history if isinstance(e, dict)][-9:] + [history_entry]
    save_settings(strategy=choice, auto_choice=choice,  # auto_choice: what «Авто» in the GUI switches back to
                  last_pick={"score": totals[win][0], "total": counts["total"], "time": time.time(),
                             "engine": engine, "choice": choice,
                             "bypass_score": counts["bypass_passed"], "bypass_total": counts["bypass_total"],
                             "before": totals["current"][0] if cur_s else None,
                             "before_bypass": before_counts["bypass_passed"] if before_counts else None,
                             "telegram": {"checked": "Telegram (приложение)" in services,
                                          "app": tg_app, "web": services.get("Telegram (веб)"),
                                          "passed": counts["telegram_passed"], "total": counts["telegram_total"],
                                          "needs_vpn": tg_app is False},
                             "services": services},
                  pick_history=history)
    if choice["picks"]:  # name what was mixed, not just "a combination"
        names = [choice["base"]] + [n for n in dict.fromkeys(choice["picks"].values()) if n != choice["base"]]
        log("Готово. Выбрано: комбинация " + " + ".join(names))
    else:
        log(f"Готово. Выбрано: {choice['base']}")
    return choice
def _services(runs: list[dict]) -> dict[str, bool]:
    """Per service (QUICK): passed in most of these runs, the status chips right after a pick."""
    out = {}
    for name, ks in QUICK.items():
        got = [r[k] is not None for r in runs for k in ks if k in r]
        if got:
            out[name] = sum(got) * 2 > len(got)
    return out


def chosen_strategy(engine: str | None = None) -> strategies.StrategyLike | None:
    from . import engine as enginemod
    eng = enginemod.normalize(engine or load_settings().get("engine"))
    c = load_settings().get("strategy")
    if not c:
        return None
    if eng == enginemod.FLOWSEAL2:
        from . import strategies2
        by = {s.name: s for s in strategies2.load_all()}
        base = by.get(c["base"])
        if base and c.get("picks"):
            try:
                return strategies2.mix("mix", {g: by[n] for g, n in c["picks"].items() if n in by}, base)
            except ValueError:  # сохранённая комбинация несовместима: работает основа, а не падаем при старте
                return base
        return base
    by = {s.name: s for s in strategies.load_all()}
    base = by.get(c["base"])
    if base and c.get("picks"):
        return strategies.mix("mix", {g: by[n] for g, n in c["picks"].items() if n in by}, base)
    return base
if __name__ == "__main__":
    auto_pick()
