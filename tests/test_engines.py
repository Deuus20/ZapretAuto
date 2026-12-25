"""Выбор движка: 1.10.4 по умолчанию, 2.0.0 включается кнопкой; разбор, argv, логи, миграция настроек."""
from pathlib import Path
from types import SimpleNamespace

from app import engine, engine2, paths, runner, settings, strategies2
from app.strategies import Profile


def test_engine2_mix_replaces_a_group_and_merges_capture_ports():
    a = strategies2.Strategy2("a", "443", "443", [Profile(["--filter-tcp=443", "--hostlist=list-google.txt",
                                                         "--lua-desync=first"])])
    b = strategies2.Strategy2("b", "443,8443", "443", [Profile(["--filter-tcp=443", "--hostlist=list-google.txt",
                                                               "--lua-desync=second"])])
    m = strategies2.mix("mix", {a.profiles[0].group: b}, a)
    assert m.profiles[0].args[-1] == "--lua-desync=second"
    assert "8443" in m.wf_tcp and m.wf_udp == "443"


def _engine_root(tmp_path: Path) -> Path:
    root = tmp_path / "engine2"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "winws2.exe").write_bytes(b"")
    (root / "lua").mkdir()
    for name in ("zapret-lib.lua", "blobs.lua", "wssize-compensate.lua", "wssize-retry.lua"):
        (root / "lua" / name).write_text("", encoding="utf-8")
    (root / "utils").mkdir()
    (root / "utils" / "youtube_ws.enabled").write_text("mode=ws-disorder\n", encoding="utf-8")
    (root / "lists").mkdir()
    return root


def _bat(*extra: str) -> str:
    return ('@echo off\n"%BIN%winws2.exe" --wf-tcp-out=80,443,%GameFilterTCP% '
            '--wf-udp-out=443,%GameFilterUDP% %YoutubeWSOptions% ^\n'
            '--lua-init=@"%LUA%zapret-lib.lua" ^\n'
            '--template=i ^\n'
            '--ipset-exclude="%LISTS%ipset-exclude.txt" ^\n'
            '--new ^\n'
            '%YoutubeWSProfile% ^\n'
            '--name="Domain TLS" --filter-tcp=443 --hostlist="%LISTS%list-google.txt" ^\n'
            '--payload=tls_client_hello --lua-desync=multisplit:pos=1 '
            + " ".join(extra) + "\n")


def test_engine2_parser_and_argv(tmp_path, monkeypatch):
    root = _engine_root(tmp_path)
    monkeypatch.setattr(engine2, "root", lambda: root)
    monkeypatch.setattr(paths, "LISTS", tmp_path / "lists")
    (tmp_path / "lists").mkdir()
    src = tmp_path / "general.bat"
    src.write_text(_bat('--ipset="%LISTS%ipset-all.txt" --new'), encoding="utf-8")
    s = strategies2.parse_bat(src)
    argv = s.argv(game_tcp=True, game_udp=True)
    assert argv[0].endswith("winws2.exe")
    assert any(a.startswith("--wf-tcp-out=80,443,1024-1934,1936-65535") for a in argv)
    assert not any(a.startswith(("--wf-tcp=", "--wf-udp=")) for a in argv)
    assert any("zapret-lib.lua" in a for a in argv)
    assert any(a.startswith("--name=GooglevideoWS") for a in argv)  # %YoutubeWSProfile%
    assert any("ipset-games.txt" in a for a in argv)  # профиль ipset-all
    assert any("ipset-exclude-vpn.txt" in a for a in argv)
    assert not [a for a in argv if "%" in a]


def test_engine2_youtube_ws_can_be_disabled(tmp_path, monkeypatch):
    root = _engine_root(tmp_path)
    (root / "utils" / "youtube_ws.enabled").write_text("mode=disabled\n", encoding="utf-8")
    monkeypatch.setattr(engine2, "root", lambda: root)
    monkeypatch.setattr(paths, "LISTS", tmp_path / "lists")
    src = tmp_path / "general.bat"
    src.write_text(_bat(), encoding="utf-8")
    argv = strategies2.parse_bat(src).argv()
    assert not any("wssize-compensate.lua" in a for a in argv)
    assert not any("GooglevideoWS" in a for a in argv)


def test_settings_migration_moves_strategy_and_drops_zapret2(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    settings.save_settings(strategy={"base": "ALT8", "picks": {}}, zapret2=True, zapret2_auto=True)
    settings.migrate()
    got = settings.load_settings()
    assert got["engine"] == "zapret1"
    assert got["engine_choice_made"] is True
    assert got["strategy_zapret1"] == {"base": "ALT8", "picks": {}}
    assert got["strategy"] == {"base": "ALT8", "picks": {}}
    assert "zapret2" not in got and "zapret2_auto" not in got


def test_settings_migration_returns_2x_users_to_1x_once(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    settings.save_settings(engine="flowseal2", engine_choice_made=True,
                           strategy={"base": "EXP", "picks": {}},
                           strategy_zapret1={"base": "ALT8", "picks": {}})
    settings.migrate()
    got = settings.load_settings()
    assert got["engine"] == "zapret1" and got["engine_default_1"] is True
    assert got["strategy"] == {"base": "ALT8", "picks": {}}
    assert got["strategy_flowseal2"] == {"base": "EXP", "picks": {}}
    # явный выбор 2.0.0 после миграции больше не сбрасывается
    settings.save_settings(engine="flowseal2", strategy={"base": "EXP", "picks": {}})
    settings.migrate()
    assert settings.load_settings()["engine"] == "flowseal2"


class _FakeProc:
    def __init__(self, argv, **kw):
        self.argv = argv

    def poll(self):
        return None

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def test_runner_engine2_has_its_own_log_and_no_uncapture(tmp_path, monkeypatch):
    root = _engine_root(tmp_path)
    monkeypatch.setattr(paths, "DATA", tmp_path)
    monkeypatch.setattr(paths, "sync_lists", lambda *a, **k: None)
    monkeypatch.setattr(runner, "kill_strays", lambda exe: None)
    monkeypatch.setattr(runner, "slim", lambda argv: (_ for _ in ()).throw(AssertionError("slim for 2.0.0")))
    monkeypatch.setattr(runner, "uncapture", lambda argv, ips: (_ for _ in ()).throw(AssertionError("uncapture")))
    monkeypatch.setattr(runner.vpn, "write_exclude", lambda: set())
    monkeypatch.setattr(runner.subprocess, "Popen", _FakeProc)
    proc = SimpleNamespace(argv=[str(root / "bin" / "winws2.exe"), "--x"])
    strategy = SimpleNamespace(argv=lambda *a, **k: proc.argv)
    r = runner.Runner("flowseal2")
    r.start(strategy)
    assert r.proc is not None
    assert (tmp_path / "logs" / "winws2.log").exists()
    r.stop()
    assert not (tmp_path / "logs" / "winws.log").exists()


def test_engine_registry_defaults():
    assert engine.normalize(None) == engine.ZAPRET1
    assert engine.normalize("unknown") == engine.ZAPRET1
    assert engine.STRATEGY_KEYS[engine.FLOWSEAL2] == "strategy_flowseal2"


def test_engine2_list_sync_keeps_full_ipset(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "VENDOR", tmp_path / "vendor")
    (tmp_path / "vendor" / "lists").mkdir(parents=True)
    monkeypatch.setattr(paths, "LISTS", tmp_path / "lists")
    (tmp_path / "lists").mkdir()
    full = "10.0.0.0/8\n" * 1000
    (tmp_path / "lists" / "ipset-all.txt").write_text(full, encoding="utf-8")
    src = tmp_path / "engine" / "lists"
    src.mkdir(parents=True)
    (src / "ipset-all.txt").write_text("203.0.113.113/32\n", encoding="utf-8")
    paths.sync_lists(src)
    assert (tmp_path / "lists" / "ipset-all.txt").read_text(encoding="utf-8") == full
    (tmp_path / "lists" / "ipset-all.txt").unlink()
    (src / "ipset-all.txt.backup").write_text(full, encoding="utf-8")
    paths.sync_lists(src)
    assert (tmp_path / "lists" / "ipset-all.txt").read_text(encoding="utf-8") == full


def test_gui_engine_switch_keeps_each_strategy(tmp_path, monkeypatch):
    from helpers import _close, _gui
    monkeypatch.setattr(engine2, "installed", lambda: True)
    app, w = _gui(tmp_path, monkeypatch)
    started = []
    monkeypatch.setattr(w, "start_runner", lambda: started.append(1) or True)
    try:
        assert w.engine == engine.ZAPRET1
        w.switch_engine(engine.FLOWSEAL2)
        assert w.engine == engine.FLOWSEAL2
        assert settings.load_settings()["engine"] == engine.FLOWSEAL2
        assert settings.load_settings()["strategy_zapret1"]["base"] == "ALT8"
        w.switch_engine(engine.ZAPRET1)
        assert w.engine == engine.ZAPRET1
        assert settings.load_settings()["strategy"]["base"] == "ALT8"
        assert started  # вернулись на сохранённую стратегию и запустили её
    finally:
        _close(app, w)


def test_bundled_engine_is_used_when_data_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "VENDOR", tmp_path / "vendor")
    bundled = tmp_path / "vendor" / "flowseal2"
    (bundled / "bin").mkdir(parents=True)
    (bundled / "bin" / "winws2.exe").write_bytes(b"")
    (bundled / "lua").mkdir()
    (bundled / "VERSION").write_text("2.0.0", encoding="utf-8")
    monkeypatch.setattr(engine2, "base", lambda: tmp_path / "data")
    assert engine2.root() == bundled and engine2.version() == "2.0.0"


def test_fresh_install_defaults_to_flowseal1(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    assert settings.first_run()
    got = settings.load_settings()
    assert got["engine"] == "zapret1" and got["engine_choice_made"] is True
