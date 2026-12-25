"""Coexistence with VPN clients: never desync VPN tunnels; test around a full-tunnel VPN."""
import re
import subprocess

import psutil

from . import paths
from .diag import system_exe

CREATE_NO_WINDOW = 0x08000000
VPN_RE = re.compile(r"vpn|wireguard|amnezia|outline|nekoray|hiddify|openvpn|warp|sing[- ]?box|clash|mihomo|"
                    r"^(meta|wg|tun|tap)\d*$|\b(tun|tap)\b", re.I)
VPN_PROCS = ("openvpn", "warp-svc", "amnezia", "wireguard", "outline", "nekoray", "hiddify", "sing-box",
             "xray", "v2ray", "clash", "mihomo", "happ", "throne")
PLACEHOLDER = "203.0.113.113/32"
# short names match only the whole exe: "throne" caught ThroneAndLiberty.exe, so the game lost its bypass
EXACT_PROCS = {"happ", "throne"}
def is_vpn_proc(name: str) -> bool:
    name = name.lower()
    if name.removesuffix(".exe") in EXACT_PROCS:
        return True
    return any(k in name for k in VPN_PROCS if k not in EXACT_PROCS)
def running_vpn_procs() -> list[str]:
    """Имена запущенных VPN-клиентов (для случая, когда адаптер называется не как VPN)."""
    try:
        return sorted({(p.info["name"] or "").lower() for p in psutil.process_iter(["name"])
                       if is_vpn_proc(p.info["name"] or "")})
    except psutil.Error:
        return []
def _routes() -> list[tuple[str, str, str, str]]:
    """IPv4 routes from `route print -4`: (dest, mask, gateway, interface ip)."""
    try:
        out = subprocess.run([system_exe("route.exe"), "print", "-4"], capture_output=True, text=True, timeout=5,
                             creationflags=CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = []
    for ln in out.splitlines():
        f = ln.split()
        if len(f) >= 5 and all(re.match(r"^\d+\.\d+\.\d+\.\d+$", x) for x in (f[0], f[1], f[3])):
            rows.append((f[0], f[1], f[2], f[3]))
    return rows
def _adapter_of(ip: str) -> str | None:
    return next((n for n, addrs in psutil.net_if_addrs().items() if any(a.address == ip for a in addrs)), None)
def server_ips() -> set[str]:
    """Public endpoints of running VPN clients: host routes via a real gateway (WireGuard/OpenVPN add one
    for their server) plus remote addresses of known VPN processes."""
    ips = {d for d, mask, gw, _ in _routes()
           if mask == "255.255.255.255" and re.match(r"^\d", gw) and not d.startswith(("127.", "224.", "255."))}
    if running_vpn_procs():  # без VPN-процесса не перебираем все соединения машины
        pids: set[int] = set()
        try:
            for p in psutil.process_iter(["name", "pid"]):
                if is_vpn_proc(p.info["name"] or ""):
                    pids.add(p.pid)
            for c in psutil.net_connections("inet"):
                if c.raddr and c.pid in pids:
                    ips.add(c.raddr.ip)
        except psutil.Error:
            pass
    return {i for i in ips if ":" not in i}
def write_exclude() -> set[str]:
    """data/lists/ipset-exclude-vpn.txt: every profile skips these, so winws never touches VPN tunnels."""
    ips = server_ips()
    paths.LISTS.mkdir(parents=True, exist_ok=True)
    f = paths.LISTS / "ipset-exclude-vpn.txt"
    text = "\n".join(sorted(ips) or [PLACEHOLDER]) + "\n"
    try:
        if f.read_text(encoding="utf-8") == text:
            return ips  # unchanged: don't touch the file (winws reloads lists on modification)
    except OSError:
        pass
    paths.write_list(f, text)
    return ips
def physical_default_ip() -> str | None:
    """IP of a physical adapter that has its own default route (to test around a full-tunnel VPN)."""
    best = None
    for d, mask, gw, ifip in _routes():
        if d == "0.0.0.0" and mask == "0.0.0.0" and re.match(r"^\d", gw):
            name = _adapter_of(ifip) or ""
            if not VPN_RE.search(name) and "radmin" not in name.lower():
                best = best or ifip
    return best
def bind_ip() -> str | None:
    """IP of a physical adapter that has its own default route (to test around a full-tunnel VPN)."""
    best = physical_default_ip()
    return best if best and not _direct_blocked(best) else None
def _direct_blocked(ip: str) -> bool:
    """A VPN kill switch (AmneziaVPN, «block traffic outside the tunnel») refuses sockets bound to the physical
    adapter with WSAEACCES: tests around the VPN are impossible then."""
    import socket
    try:
        with socket.socket() as s:
            s.settimeout(1.5)
            s.bind((ip, 0))
            return s.connect_ex(("1.1.1.1", 443)) == 10013
    except OSError as e:
        return getattr(e, "winerror", None) == 10013
def restart_discord() -> list[str]:
    """Discord keeps its gateway and voice connections made through the VPN after it's switched off and hangs on
    «connecting» until restarted. Relaunched through explorer: started from our elevated process it would run as
    admin (no drag-and-drop from Explorer, its own settings folder rights)."""
    import time

    from .diag import DISCORD_BUILDS
    names = {n.lower() for n in DISCORD_BUILDS.values()}
    exes = {}
    for p in psutil.process_iter(["name", "exe"]):
        n = (p.info["name"] or "").lower()
        if n in names and p.info["exe"]:
            exes[n] = p.info["exe"]  # renderer/GPU helpers share the exe
    for n in exes:
        subprocess.run([system_exe("taskkill.exe"), "/F", "/T", "/IM", n], capture_output=True, timeout=10,
                       creationflags=CREATE_NO_WINDOW)
    end = time.time() + 5
    while exes and time.time() < end and any((p.info["name"] or "").lower() in exes
                                             for p in psutil.process_iter(["name"])):
        time.sleep(0.3)
    for exe in exes.values():
        subprocess.Popen([system_exe("explorer.exe"), exe], creationflags=CREATE_NO_WINDOW)
    return list(exes)
