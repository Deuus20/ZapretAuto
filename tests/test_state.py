"""Настройки, статистика, журнал, пользовательские списки."""
import time
from pathlib import Path

import pytest

from app import lists, paths, settings, stats


def test_settings_atomic_and_corrupt_tolerant(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    settings.save_settings(a=1)
    settings.save_settings(b=2)
    assert settings.load_settings() == {"a": 1, "b": 2}
    (tmp_path / "settings.json").write_text("{broken", encoding="utf-8")
    settings._cache = None
    assert settings.load_settings() == {}
    assert (tmp_path / "settings.json.bad").exists()

def test_stats_uptime_and_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    t = [1000.0]
    monkeypatch.setattr(stats.time, "time", lambda: t[0] + 86400 * 100)
    stats.record("start")
    t[0] += 3600
    stats.record("check", ok=True)
    stats.record("check", ok=False)
    stats.record("stop")
    s = stats.summary(7)
    assert s["uptime_h"] == 1.0 and s["checks"] == 2 and s["ok_pct"] == 50

def test_settings_with_bom(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    (tmp_path / "settings.json").write_text('{"a": 1}', encoding="utf-8-sig")
    assert settings.load_settings() == {"a": 1}


def test_settings_bad_encoding_is_quarantined_not_fatal(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    (tmp_path / "settings.json").write_bytes(b'{"a": "\xff"}')
    settings._cache = None
    assert settings.load_settings() == {}
    assert (tmp_path / "settings.json.bad").exists()


def test_malformed_known_settings_shapes_are_normalized(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(paths, "DATA", tmp_path)
    (tmp_path / "settings.json").write_text(json.dumps({
        "strategy": "ALT8", "auto_choice_zapret1": {"base": 5},
        "games": {"ok.exe": {"ips": []}, "bad.exe": "x"}, "games_exclude": ["a.exe", 5],
        "nocapture": {"a.exe": ["1.2.3.4", 5]}, "pick_history": [{"ok": 1}, "bad"],
        "games_profiles": [], "last_pick": "x",
    }), encoding="utf-8")
    settings._cache = None
    got = settings.load_settings()
    assert "strategy" not in got and "auto_choice_zapret1" not in got
    assert got["games"] == {"ok.exe": {"ips": []}}
    assert got["games_exclude"] == ["a.exe"] and got["nocapture"] == {"a.exe": ["1.2.3.4"]}
    assert got["pick_history"] == [{"ok": 1}] and got["games_profiles"] == {}
    assert "last_pick" not in got


def test_stats_bad_encoding_is_tolerated(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    (tmp_path / "stats.json").write_bytes(b'[{"t": 1, "k": "\xff"}]')
    assert stats.summary() == {"days": 7, "checks": 0, "ok_pct": None, "repicks": 0, "last_repick": None,
                               "crashes": 0, "ipset": 0, "uptime_h": 0.0, "switches": []}


def test_sync_lists_does_not_recopy_unchanged_files(tmp_path, monkeypatch):
    import shutil
    vendor = tmp_path / "vendor"
    (vendor / "lists").mkdir(parents=True)
    (vendor / "lists" / "list-general.txt").write_text("example.com\n", encoding="utf-8")
    monkeypatch.setattr(paths, "VENDOR", vendor)
    calls = []
    real = shutil.copy2
    monkeypatch.setattr(shutil, "copy2", lambda a, b: calls.append((a, b)) or real(a, b))
    paths.sync_lists()
    first = len(calls)
    paths.sync_lists()
    assert first >= 1 and len(calls) == first  # неизменённый список второй раз не копируется

def test_user_domain_add_remove(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "LISTS", tmp_path)
    (tmp_path / "list-general-user.txt").write_text("# Never leave this file empty\ndomain.example.abc", encoding="utf-8")
    assert lists.add_user_domain("Example.org") is True
    assert lists.add_user_domain("example.org") is False  # case-insensitive duplicate
    text = (tmp_path / "list-general-user.txt").read_text(encoding="utf-8")
    assert text.splitlines()[-1] == "Example.org" and "abcExample" not in text  # added on its own line
    lists.remove_user_domain("EXAMPLE.org")
    assert "example" not in (tmp_path / "list-general-user.txt").read_text(encoding="utf-8").lower().replace(
        "domain.example.abc", "")

def test_user_exclude_list_never_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "LISTS", tmp_path)
    assert lists.add_user_domain("bank.ru", "list-exclude-user.txt")
    assert (tmp_path / "list-exclude-user.txt").read_text(encoding="utf-8") == "bank.ru\n"
    lists.remove_user_domain("bank.ru", "list-exclude-user.txt")
    assert (tmp_path / "list-exclude-user.txt").read_text(encoding="utf-8") == "domain.example.abc\n"  # winws needs 1

def test_stats_daily_counts_problems(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    stats.record("check", ok=True)
    stats.record("check", ok=False)
    stats.record("crash")
    stats.record("repick", reason="x")
    days = stats.daily(7)
    assert len(days) == 7 and days[-1]["day"] == time.strftime("%d.%m")
    assert {k: days[-1][k] for k in ("checks", "fails", "crashes", "repicks")} == \
        {"checks": 2, "fails": 1, "crashes": 1, "repicks": 1}
    assert all(d["checks"] == 0 for d in days[:-1])


def test_stats_uptime_counts_a_start_older_than_the_window(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(paths, "DATA", tmp_path)
    now = time.time()
    (tmp_path / "stats.json").write_text(json.dumps(
        [{"t": now - 10 * 86400, "k": "start"}]  # обход работает уже десять дней без stop
    ), encoding="utf-8")
    assert stats.summary(7)["uptime_h"] == 168.0

def test_settings_nested_edit_does_not_leak_into_cache(monkeypatch, tmp_path):
    from app import paths, settings
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings.save_settings(strategy={"base": "a", "picks": {}})
    settings.load_settings()["strategy"]["picks"]["Discord"] = "x"  # edited, never saved
    assert settings.load_settings()["strategy"]["picks"] == {}

def test_first_run_defaults_only_on_fresh_install(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    assert settings.first_run() and settings.load_settings() == settings.FIRST_RUN
    settings.save_settings(game_watch=False)
    assert not settings.first_run() and settings.load_settings()["game_watch"] is False   # user's choice kept

def test_locked_settings_are_not_wiped(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    settings.save_settings(strategy={"base": "ALT8"}, a=1)
    settings._cache = None
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError("locked"))
                        if self.name == "settings.json" else real(self, *a, **k))
    monkeypatch.setattr(settings.time, "sleep", lambda s: None)
    assert settings.load_settings() == {}                                  # transient: not quarantined
    with pytest.raises(OSError):
        settings.save_settings(b=2)                                        # refuses to write over unread settings
    monkeypatch.setattr(Path, "read_text", real)
    assert settings.load_settings() == {"strategy": {"base": "ALT8"}, "a": 1}
    assert not (tmp_path / "settings.json.bad").exists()

def test_stats_uptime_without_stop_and_locked_file(tmp_path, monkeypatch):
    import json as _json

    monkeypatch.setattr(paths, "DATA", tmp_path)
    now = time.time()
    ev = [{"t": now - 7200, "k": "start"}, {"t": now - 6000, "k": "check", "ok": True},   # killed, PC off
          {"t": now - 600, "k": "start"}, {"t": now - 300, "k": "stop"}]
    (tmp_path / "stats.json").write_text(_json.dumps(ev), encoding="utf-8")
    assert stats.summary()["uptime_h"] == round((1200 + 300) / 3600, 1)
    from pathlib import Path
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError("locked")))
    stats.record("crash")                                                  # no exception, history kept
    monkeypatch.undo()
    assert len(_json.loads((tmp_path / "stats.json").read_text(encoding="utf-8"))) == 4


def test_portable_data_is_locked_only_in_portable_copy(tmp_path, monkeypatch):
    """Портативная копия: data, lists, presets и settings.json запираются от других учётных записей."""
    calls = []
    monkeypatch.setattr(paths, "PORTABLE", True)
    monkeypatch.setattr(paths, "_lock_down", lambda p: calls.append(Path(p)) or True)
    (tmp_path / "lists").mkdir()
    (tmp_path / "presets").mkdir()
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    assert paths.ensure_data_locked(tmp_path) is True
    assert {tmp_path, tmp_path / "lists", tmp_path / "presets", tmp_path / "settings.json"} <= set(calls)
    calls.clear()
    monkeypatch.setattr(paths, "PORTABLE", False)
    assert paths.ensure_data_locked(tmp_path) is False
    assert calls == []


def test_stats_tolerates_valid_but_broken_json(tmp_path, monkeypatch):
    """A valid JSON list of non-events (null, numbers, missing keys, absurd timestamps) must not crash the app."""
    import json as _json

    monkeypatch.setattr(paths, "DATA", tmp_path)
    now = time.time()
    (tmp_path / "stats.json").write_text(_json.dumps([
        1, "x", None, {"t": "bad", "k": "check"}, {"t": now, "k": 5}, {"k": "start"},
        {"t": 1e300, "k": "check"}, {"t": 10 ** 1000, "k": "check"}, {"t": True, "k": "check"},
        {"t": now - 60, "k": "check", "ok": True},
    ]), encoding="utf-8")
    s = stats.summary(7)
    assert s["checks"] == 1 and s["ok_pct"] == 100
    assert len(stats.daily(7)) == 7
    stats.record("crash")  # no exception, the one valid event survives
    left = _json.loads((tmp_path / "stats.json").read_text(encoding="utf-8"))
    assert [e["k"] for e in left] == ["check", "crash"]


def test_stats_non_list_json_does_not_crash(tmp_path, monkeypatch):
    import json as _json

    monkeypatch.setattr(paths, "DATA", tmp_path)
    (tmp_path / "stats.json").write_text('{"not": "a list"}', encoding="utf-8")
    assert stats.summary()["checks"] == 0 and len(stats.daily(7)) == 7
    stats.record("start")
    assert [e["k"] for e in _json.loads((tmp_path / "stats.json").read_text(encoding="utf-8"))] == ["start"]


def test_migration_keeps_latest_manual_2x_choice_and_auto_per_engine(tmp_path, monkeypatch):
    """While 2.0.0 is active its latest manual pick lives in `strategy`: it must not be lost on migration."""
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    now = time.time()
    settings.save_settings(engine="flowseal2", engine_choice_made=True, engine_default_1=True,
                           strategy={"base": "EXP", "picks": {}},
                           strategy_zapret1={"base": "ALT8", "picks": {}},
                           strategy_flowseal2={"base": "ALT8", "picks": {}},  # stale after a manual choice
                           auto_choice={"base": "EXP", "picks": {}},
                           last_pick={"score": 1, "total": 2, "time": now})
    settings.migrate()
    got = settings.load_settings()
    assert got["engine"] == "flowseal2" and got["strategy"] == {"base": "EXP", "picks": {}}
    assert got["strategy_flowseal2"] == {"base": "EXP", "picks": {}}
    assert got["auto_choice_flowseal2"] == {"base": "EXP", "picks": {}} and "auto_choice" not in got
    assert "auto_choice_zapret1" not in got
    assert got["last_pick_engine"] == "flowseal2"


def test_migration_assigns_legacy_auto_to_its_engine_not_active(tmp_path, monkeypatch):
    """A shared legacy auto_choice was 2.0.0's pick while 1.x is active: it must not become 1.x's «Авто»."""
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    settings.save_settings(engine="zapret1", engine_choice_made=True, engine_default_1=True,
                           strategy={"base": "ALT8", "picks": {}},
                           strategy_zapret1={"base": "ALT8", "picks": {}},
                           strategy_flowseal2={"base": "EXP", "picks": {}},
                           auto_choice={"base": "EXP", "picks": {}},
                           last_pick={"score": 1, "total": 2, "time": time.time()})
    settings.migrate()
    got = settings.load_settings()
    assert got["auto_choice_flowseal2"] == {"base": "EXP", "picks": {}}
    assert "auto_choice_zapret1" not in got and "auto_choice" not in got
    assert got["last_pick_engine"] == "flowseal2"


def test_issue_title_is_redacted_and_header_names_active_engine(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    from app import logs, tester
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    monkeypatch.setenv("USERNAME", "Ivan")
    monkeypatch.setattr(tester, "chosen_strategy", lambda *a, **k: None)
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    settings.save_settings(engine="zapret1", strategy={"base": "ALT8", "picks": {}})
    url = logs.issue_url("Discord 8.8.8.8 у Ivan не грузится", None)
    q = parse_qs(urlparse(url).query)
    title = q["title"][0]
    assert "8.8.8.8" not in title and "Ivan" not in title and "<ip>" in title and "<user>" in title
    assert "Flowseal 1.10.4" in q["body"][0] and "zapret 1.10.4" not in q["body"][0]


def test_issue_header_and_report_use_flowseal_2_when_active(tmp_path, monkeypatch):
    import json as _json
    import zipfile
    from urllib.parse import parse_qs, urlparse

    from app import engine, logs, tester
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    monkeypatch.setattr(paths, "DATA", data)
    monkeypatch.setattr(logs, "LOG_DIR", data / "logs")
    monkeypatch.setattr(tester, "chosen_strategy", lambda *a, **k: None)
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    settings._cache = None
    settings.save_settings(engine="flowseal2", engine_choice_made=True, engine_default_1=True,
                           strategy={"base": "EXP", "picks": {}})
    (data / "logs" / "winws2.log").write_text("winws2 started", encoding="utf-8")
    url = logs.issue_url("YouTube не грузится", None)
    body = parse_qs(urlparse(url).query)["body"][0]
    assert "Flowseal 2.0.0" in body and "1.10.4" not in body
    monkeypatch.setattr(logs, "report_argv", lambda: None)
    monkeypatch.setattr(engine, "strategies_for", lambda e: [])
    dest = tmp_path / "report.zip"
    logs.make_report(dest)
    with zipfile.ZipFile(dest) as z:
        names = z.namelist()
        info = _json.loads(z.read("info.json"))
    assert "logs/winws2.log" in names
    assert info["engine"] == "flowseal2" and info["engine_version"] == "2.0.0"
    assert info["engine_title"] == "Flowseal 2.0.0" and info["strategies"] == []
    assert "1.10.4" not in _json.dumps(info, ensure_ascii=False)
