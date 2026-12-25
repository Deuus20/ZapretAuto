"""Общая база игровых адресов и отчёты (диагностика)."""
import json

import pytest
from helpers import _games_mod

from app import gamewatch, logs, paths, settings, sharedb


def test_report_redacts_user_name():
    assert logs._redact(r"C:\Users\Ivan\AppData\x") == r"C:\Users\<user>\AppData\x"
    assert logs._redact("c:/users/Ivan/x") == "c:/users/<user>/x"
    assert logs._redact(r"D:\Users\Ivan\x") == r"D:\Users\<user>\x"   # профиль не только на C:


def test_public_report_hides_ipv6_and_other_drives():
    text = "connect 2a00:1450:4001:81b::200e and 8.8.8.8 and 192.168.1.5 and D:\\Users\\Danil\\x"
    out = logs._redact_public(text)
    assert "2a00:1450" not in out and "8.8.8.8" not in out and "<ip>" in out
    assert "192.168.1.5" in out          # адрес своей сети не скрываем: он нужен для разбора
    assert "Danil" not in out and "D:\\Users\\<user>" in out


def test_public_report_hides_ip_with_port():
    """`1.2.3.4:443` раньше проходил целиком: токен с портом не разбирался как адрес."""
    for text, want in (("connect 1.2.3.4:443", "connect <ip>:443"),
                       ("https://8.8.8.8:443/x", "https://<ip>:443/x"),
                       ("udp 77.88.8.8:53", "udp <ip>:53")):
        assert logs._redact_public(text) == want
    assert logs._redact_public("192.168.1.5:8080") == "192.168.1.5:8080"  # своя сеть остаётся


def test_games_db_needs_two_reporters():
    m = _games_mod()
    def body(g, w=()):
        return "```json\n" + json.dumps({"app": "1.2.0", "games": g, "web": list(w)}) + "\n```"
    db = m.merge({}, m.parse(body({"game.exe": ["9.9.9.9", "8.8.4.4"]}, ["3.164.206.0/24"])), "alice")
    assert db["games"] == {} and db["web"] == []                      # one person is not enough
    db = m.merge(db, m.parse(body({"game.exe": ["9.9.9.9"]})), "alice")
    assert db["games"] == {}                                          # the same person twice still is not
    db = m.merge(db, m.parse(body({"game.exe": ["9.9.9.9"]}, ["3.164.206.0/24"])), "Bob")
    assert db["games"] == {"game.exe": ["9.9.9.9"]} and db["web"] == ["3.164.206.0/24"]
    for bad in ({"game.exe": ["192.168.1.1"]}, {"../x.exe": ["9.9.9.9"]}, {"g.exe": "9.9.9.9"}):
        with pytest.raises(ValueError):
            m.parse(body(bad))
    with pytest.raises(ValueError):
        m.parse(body({}, ["10.0.0.0/24"]))


def test_games_report_url_fits():
    ips = [f"9.{a}.{b}.1" for a in range(10) for b in range(100)]
    url = sharedb.games_report_url("1.2.0", {"big.exe": ips, "small.exe": ["9.9.9.9"]}, ["3.164.206.0/24"])
    assert len(url) <= sharedb.MAX_URL and "small.exe" in url and "%5Bgames%5D" in url


def test_games_db_schema_is_validated():
    """Битые типы и приватные адреса из общего JSON не должны ломать загрузку или попадать в обход."""
    assert sharedb.clean_games_db({"games": [], "web": []}) is None
    assert sharedb.clean_games_db({"games": {}, "web": "x"}) is None
    got = sharedb.clean_games_db({
        "games": {"ok.exe": ["9.9.9.9", "10.0.0.1", "bad", 5, "9.9.9.9"],
                  "../evil.exe": ["8.8.8.8"], "bad.exe": "9.9.9.9"},
        "web": ["4.4.4.0/24", "10.1.1.0/24", "x", 5],
    })
    assert got == {"games": {"ok.exe": ["9.9.9.9"]}, "web": ["4.4.4.0/24"]}


def test_broken_shared_games_db_falls_back_to_cache(tmp_path, monkeypatch):
    from app import sharedb
    settings.save_settings(games={}, games_schema=2)
    monkeypatch.setattr(sharedb, "games_db", lambda: None)
    cache = paths.DATA / "games-db.json"
    cache.write_text(
        json.dumps({"games": {"ok.exe": ["9.9.9.9"]}, "web": []}), encoding="utf-8")
    assert gamewatch.GameWatcher._load_shared_db() == (False, {"games": {"ok.exe": ["9.9.9.9"]}, "web": []})
    cache.write_text(json.dumps({"games": [], "web": []}), encoding="utf-8")
    assert gamewatch.GameWatcher._load_shared_db() == (False, {})


def test_issue_report_is_redacted_and_fits(tmp_path, monkeypatch):
    from urllib.parse import unquote

    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    lines = [f"2026-10-20 01:00:{i:02d} INFO VPN сервер 185.1.2.{i % 250} C:/Users/Danil/x 192.168.1.5 " + "x" * 80
             for i in range(400)]
    (tmp_path / "zapretauto.log").write_text("\n".join(lines), encoding="utf-8")
    url = logs.issue_url("Discord не грузится", [{"label": "Подмена DNS", "level": "err", "detail": "youtube.com"},
                                                 {"label": "BFE", "level": "ok", "detail": "Running"}])
    text = unquote(url)
    assert len(url) <= logs.ISSUE_URL_MAX and "[log]" in text and "Discord не грузится" in text
    assert "Подмена DNS" in text and "BFE" not in text            # only problems from diagnostics
    assert "185.1.2." not in text and "<ip>" in text and "192.168.1.5" in text  # public IPs hidden, LAN kept
    assert "Danil" not in text and "01:00:" in text               # user name hidden; log tail included


def test_shared_games_db_retried_when_offline_at_start(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    monkeypatch.setattr(paths, "LISTS", tmp_path / "lists")
    settings._cache = None
    settings.save_settings(games={}, games_schema=2)
    answers = [None, None, {"games": {}, "web": ["4.4.4.0/24"]}]
    monkeypatch.setattr(sharedb, "games_db", lambda: answers.pop(0))
    monkeypatch.setattr(gamewatch, "KNOWN_WEB_HOSTS", ())
    w = gamewatch.GameWatcher(lambda: None, log=lambda m: None)
    waits = []
    monkeypatch.setattr(w._stop_ev, "wait", lambda t: waits.append(t) or False)
    try:
        w._resolve_known()
        assert waits == [120, 240] and "4.4.4.0/24" in w._web_nets and not answers
    finally:
        w.stop()
