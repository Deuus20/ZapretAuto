"""User list helpers and ipset update."""
import ipaddress
import shutil

import requests

from . import paths

IPSET_URL = ("https://raw.githubusercontent.com/Flowseal/zapret-discord-youtube/refs/heads/main/"
             ".service/ipset-service.txt")
MAX_IPSET_BYTES = 4 * 1024 * 1024  # список сетей: ~1 МБ у Flowseal; всё, что сильно больше, - не он
def _valid_cidr(line: str) -> bool:
    """Настоящий адрес/подсеть, а не похожая на адрес строка: winws не должен получить 999.999.999.999."""
    try:
        ipaddress.ip_network(line, strict=False)
    except ValueError:
        return False
    return True
def update_ipset(log=print) -> bool:
    try:
        # requests берёт корни из certifi: на чистой системе системное хранилище может быть пустым
        # (в Windows Sandbox urllib падал с CERTIFICATE_VERIFY_FAILED, хотя тот же GitHub открывался).
        with requests.get(IPSET_URL, timeout=30, headers={"User-Agent": "ZapretAuto"}, stream=True) as r:
            if r.status_code != 200:
                raise requests.RequestException(f"HTTP {r.status_code}")
            declared = r.headers
            size = declared.get("Content-Length") if declared else None
            if size and size.isdigit() and int(size) > MAX_IPSET_BYTES:
                log(f"ipset: ответ слишком большой ({int(size)} байт, лимит {MAX_IPSET_BYTES})")
                return False
            raw = bytearray()
            for chunk in r.iter_content(64 * 1024):
                raw += chunk
                if len(raw) > MAX_IPSET_BYTES:  # лимит и на случай отсутствия/вранья Content-Length
                    log(f"ipset: ответ больше лимита {MAX_IPSET_BYTES} байт")
                    return False
    except requests.RequestException as e:
        log(f"ipset: ошибка загрузки: {e}")
        return False
    text = bytes(raw).decode("utf-8", "replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        log("ipset: пустой ответ")
        return False
    bad = [ln for ln in lines if not _valid_cidr(ln)]
    if bad:
        log(f"ipset: некорректные строки ({len(bad)}), например {bad[0][:60]!r}")
        return False
    paths.LISTS.mkdir(parents=True, exist_ok=True)
    dst = paths.LISTS / "ipset-all.txt"
    if dst.exists():
        shutil.copy2(dst, dst.with_name(dst.name + ".bak"))
    paths.write_list(dst, "\n".join(lines) + "\n")
    # keep sync_lists from reverting it to the vendor copy
    (paths.LISTS / "ipset-all.txt.custom").write_text("updated from GitHub\n", encoding="utf-8")
    import time

    from .settings import save_settings
    save_settings(ipset_updated=time.time())
    log(f"ipset: обновлено, записей: {len(lines)}")
    return True
DOMAIN_PLACEHOLDER = "domain.example.abc"  # winws refuses empty lists: upstream keeps this dummy entry
def add_user_domain(domain: str, name: str = "list-general-user.txt") -> bool:
    """Add a domain to a user hostlist (bypass it, or with list-exclude-user.txt: leave it alone).
    False if already there."""
    f = paths.LISTS / name
    lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    if domain.lower() in {ln.strip().lower() for ln in lines}:
        return False
    paths.write_list(f, "\n".join([ln for ln in lines if ln.strip()] + [domain]) + "\n")
    return True
def remove_user_domain(domain: str, name: str = "list-general-user.txt") -> None:
    f = paths.LISTS / name
    if f.exists():
        keep = [ln for ln in f.read_text(encoding="utf-8").splitlines()
                if ln.strip() and ln.strip().lower() != domain.lower()]
        if not any(not ln.strip().startswith("#") for ln in keep):
            keep.append(DOMAIN_PLACEHOLDER)
        paths.write_list(f, "\n".join(keep) + "\n")
def user_list_paths() -> dict:
    return {
        "list-general-user.txt": paths.LISTS / "list-general-user.txt",
        "list-exclude-user.txt": paths.LISTS / "list-exclude-user.txt",
        "ipset-exclude-user.txt": paths.LISTS / "ipset-exclude-user.txt",
        "games_manual": paths.DATA / "games_manual.txt",
    }
TELEGRAM_CIDR_URL = "https://core.telegram.org/resources/cidr.txt"
MAX_TELEGRAM_BYTES = 512 * 1024
# fallback: Telegram's published IPv4 ranges (core.telegram.org itself is often unreachable)
TELEGRAM_CIDRS = [
    "91.105.192.0/23", "91.108.4.0/22", "91.108.8.0/22", "91.108.12.0/22", "91.108.16.0/22",
    "91.108.20.0/22", "91.108.56.0/22", "95.161.64.0/20", "149.154.160.0/20", "185.76.151.0/24",
]
def set_telegram(on: bool, log=print) -> None:
    """Fill (or clear) data/lists/ipset-telegram.txt, which every ipset profile also reads."""
    f = paths.LISTS / "ipset-telegram.txt"
    paths.LISTS.mkdir(parents=True, exist_ok=True)
    if not on:
        paths.write_list(f, "203.0.113.113/32\n")
        return
    cidrs = TELEGRAM_CIDRS
    try:
        with requests.get(TELEGRAM_CIDR_URL, timeout=8, stream=True) as r:
            if r.status_code != 200:
                raise requests.RequestException(f"HTTP {r.status_code}")
            size = (r.headers.get("Content-Length") or "")
            if size.isdigit() and int(size) > MAX_TELEGRAM_BYTES:
                raise requests.RequestException("ответ слишком большой")
            raw = bytearray()
            for chunk in r.iter_content(64 * 1024):
                raw += chunk
                if len(raw) > MAX_TELEGRAM_BYTES:
                    raise requests.RequestException("ответ слишком большой")
        got = [ln.strip() for ln in raw.decode("utf-8", "replace").splitlines() if _valid_cidr(ln.strip())]
        if len(got) >= 5:
            cidrs = got
    except requests.RequestException:
        pass
    paths.write_list(f, "\n".join(cidrs) + "\n")
    log(f"Telegram: {len(cidrs)} подсетей добавлено в обход")
