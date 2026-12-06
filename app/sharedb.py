"""Provider name lookup and the shared game-server base.

Стратегии больше не публикуются и не берутся из общей базы: чужая комбинация устаревает
за недели и не знает, что у вас появился вариант лучше. Осталась только база игровых адресов."""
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
        org = get_retry("https://ipinfo.io/json", tries=2, timeout=8).json().get("org", "")
    except (requests.RequestException, ValueError):
        return None
    m = re.match(r"(AS\d+)\s*(.*)", org)
    return (m.group(1), m.group(2).strip()) if m else None


GAMES_FILE = "games-db.json"
MAX_URL = 7500  # GitHub drops prefilled issue text beyond ~8 KB of URL


def games_db() -> dict | None:
    """Crowd-sourced game servers {"games": {exe: [ip]}, "web": [net]}: each address sent by 2+ people."""
    try:
        db = _get_json(GAMES_FILE)
    except (requests.RequestException, ValueError):
        return None
    return db if isinstance(db, dict) else None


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
