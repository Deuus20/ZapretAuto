"""Provider name lookup and the shared game-server base.

Стратегии больше не публикуются и не берутся из общей базы: чужая комбинация устаревает
за недели и не знает, что у вас появился вариант лучше. Осталась только база игровых адресов."""
import ipaddress
import json
import re
from urllib.parse import quote

import requests

from .netcache import get_json, get_retry
from .updater import APP_REPO, app_raw_urls


def _get_json(name: str):
    """A JSON file from our repo on GitHub. Raises if it can't be read. Повторные чтения идут из кэша ETag."""
    return get_json(app_raw_urls(name)[0], timeout=8)


def isp() -> tuple[str, str] | None:
    """(ASN like 'AS25513', ISP name) of the current connection."""
    try:
        r = get_retry("https://ipinfo.io/json", tries=2, timeout=8)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            return None
        org = data.get("org", "")
    except (requests.RequestException, ValueError, AttributeError):
        return None
    if not isinstance(org, str):
        return None
    m = re.match(r"(AS\d+)\s*(.*)", org)
    return (m.group(1), m.group(2).strip()) if m else None


GAMES_FILE = "games-db.json"
MAX_URL = 7500  # GitHub drops prefilled issue text beyond ~8 KB of URL
MAX_DB_GAMES, MAX_DB_IPS, MAX_DB_WEB = 500, 256, 512
_DB_EXE = re.compile(r"^[a-z0-9][a-z0-9 ._()+-]{0,79}\.exe$")


def _public_ipv4(ip: str) -> bool:
    try:
        a = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return a.is_global and not a.is_multicast


def clean_games_db(db) -> dict | None:
    """Проверить схему games-db.json и оставить только безопасные записи.

    В базе могут быть только {"games": {exe: [публичные IPv4]}, "web": ["a.b.c.0/24", ...]}.
    Битые типы, чужие имена файлов, приватные адреса и огромные массивы отбрасываются: иначе один
    испорченный JSON (или подменённый ответ) роняет загрузку игр или добавляет сети в обход.
    Возвращает None, если это вообще не база игр (тогда вызывающий возьмёт последнюю копию)."""
    if not isinstance(db, dict):
        return None
    raw_games, raw_web = db.get("games"), db.get("web")
    if not isinstance(raw_games, dict) or not isinstance(raw_web, list):
        return None
    games: dict[str, list[str]] = {}
    for exe, ips in list(raw_games.items())[:MAX_DB_GAMES]:
        if not isinstance(exe, str) or not _DB_EXE.match(exe.lower()) or not isinstance(ips, list):
            continue
        good = [ip for ip in ips[:MAX_DB_IPS] if isinstance(ip, str) and _public_ipv4(ip)]
        if good:
            games[exe] = sorted(dict.fromkeys(good))[:MAX_DB_IPS]
    web = [n for n in raw_web
           if isinstance(n, str) and n.endswith(".0/24") and _public_ipv4(n[:-3])]
    return {"games": games, "web": sorted(dict.fromkeys(web))[:MAX_DB_WEB]}


def games_db() -> dict | None:
    """Crowd-sourced game servers {"games": {exe: [ip]}, "web": [net]}: each address sent by 2+ people."""
    try:
        db = _get_json(GAMES_FILE)
    except (requests.RequestException, ValueError):
        return None
    return clean_games_db(db)


def games_report_url(app_version: str, games: dict[str, list[str]], web: list[str]) -> str:
    """Prefilled issue with learned game servers; big lists are trimmed to fit the URL."""
    games = {k: sorted(v) for k, v in games.items() if v}
    web = sorted(web)
    while True:
        body = {"app": app_version, "games": games, "web": web}
        text = ("Автоматический отчёт ZapretAuto: адреса серверов игр. Не меняйте блок ниже.\n\n```json\n"
                + json.dumps(body, separators=(",", ":")) + "\n```\n")
        title = "[games] " + ", ".join(sorted(games))[:100]
        url = f"https://github.com/{APP_REPO}/issues/new?title={quote(title)}&body={quote(text)}"
        if len(url) <= MAX_URL:
            return url
        big = max(games, key=lambda k: len(games[k]), default=None)
        if web and (big is None or len(web) >= len(games[big])):
            web = web[:len(web) // 2]
        elif big is not None:
            games[big] = games[big][:len(games[big]) // 2]
            if not games[big]:
                games.pop(big)
        else:
            return url
