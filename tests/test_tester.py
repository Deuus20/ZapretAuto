"""Подбор стратегии, замеры, ipset."""
import time

import pytest
from helpers import _fake_pick_env

from app import gamewatch, paths, settings, tester


def test_auto_pick_keeps_strategy_when_nothing_is_blocked(tmp_path, monkeypatch):
    tester = _fake_pick_env(monkeypatch, tmp_path, baseline_ok=9)
    settings.save_settings(strategy={"base": "ALT12", "picks": {}})
    logs = []
    assert tester.auto_pick(logs.append) == {"base": "ALT12", "picks": {}}
    assert any("почти ничего не блокируется" in m for m in logs)

def test_auto_pick_engine2_current_does_not_crash(tmp_path, monkeypatch):
    from app import engine as enginemod
    from app import strategies2
    monkeypatch.setattr(paths, "DATA", tmp_path)
    monkeypatch.setattr(paths, "LISTS", tmp_path / "lists")
    (tmp_path / "lists").mkdir()
    settings._cache = None
    settings.save_settings(engine="flowseal2", strategy={"base": "A", "picks": {}}, mix_flowseal2=True)
    targets = [tester.Target(f"T{i}", "https://x", group="tcp:443:list-google" if i < 2 else "tcp:80,443:list-general")
               for i in range(4)]
    monkeypatch.setattr(tester, "Runner", lambda eng: type("R", (), {"stop": lambda self: None})())
    monkeypatch.setattr(tester, "load_targets", lambda *a, **k: targets)
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    monkeypatch.setattr(tester, "probe_all", lambda ts: {t.key: (0.1 if i < 1 else None) for i, t in enumerate(ts)})
    monkeypatch.setattr(tester, "test_strategy", lambda runner, s, ts: {t.key: 0.1 for t in ts})
    a = strategies2.Strategy2("A", "443", "443", [])
    b = strategies2.Strategy2("B", "443", "443", [])
    monkeypatch.setattr(enginemod, "strategies_for", lambda eng: [a, b])
    out = tester._auto_pick(lambda m: None, lambda: False, "flowseal2")
    assert out["base"] == "A" and out.get("picks") == {}


def test_auto_pick_aborts_on_vpn_without_bypass_route(tmp_path, monkeypatch):
    tester = _fake_pick_env(monkeypatch, tmp_path, baseline_ok=3, vpn="AmneziaVPN", bind=None)
    logs = []
    assert tester.auto_pick(logs.append) == {}
    assert any("VPN" in m for m in logs)

def test_quick_check_majority(tmp_path, monkeypatch):
    from app import tester
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    monkeypatch.setattr(tester, "egress_ip", lambda: "1.2.3.4")
    keys = ["DiscordMain", "DiscordGateway", "DiscordCDN", "YouTubeWeb", "YouTubeImage", "YouTubeVideoRedirect",
            "STUN_Google19302"]
    monkeypatch.setattr(tester, "load_targets", lambda: [tester.Target(k, "https://x") for k in keys])
    ok = {"DiscordMain", "DiscordGateway", "YouTubeImage", "STUN_Google19302"}
    monkeypatch.setattr(tester, "probe_all", lambda ts: {t.key: (0.1 if t.key in ok else None) for t in ts})
    monkeypatch.setattr(tester.time, "sleep", lambda s: None)
    r = tester.quick_check(light=True)
    assert r["Discord"] is True and r["YouTube"] is False and r["Голос Discord"] is True
    assert r["Telegram (веб)"] is False and r["Telegram (приложение)"] is False  # checked with the option off

def test_quick_check_speed_sample_is_hourly(monkeypatch):
    """The periodic check skips the 1 MB test; once an hour it adds a short sample instead."""
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    monkeypatch.setattr(tester, "egress_ip", lambda: "1.2.3.4")
    monkeypatch.setattr(tester, "load_targets", lambda: [tester.Target("YouTubeSpeed", "speed://youtube")])
    seen = []

    def probe_all(ts):
        seen.extend(t.key for t in ts)
        return {t.key: 0.1 for t in ts}
    monkeypatch.setattr(tester, "probe_all", probe_all)
    r = tester.quick_check(light=True)
    assert "YouTubeSpeedLight" not in seen and r.get("Скорость YouTube") is None
    r = tester.quick_check(light=True, speed=True)
    assert "YouTubeSpeedLight" in seen and r["Скорость YouTube"] is True
    assert "TelegramDC2" in seen and "TelegramDC4" in seen  # Telegram gets its own probes in every check

def test_telegram_ws_alive(monkeypatch):
    """WS-канал Telegram жив, если отвечает хотя бы один из kws*: тогда нужен прокси, а не VPN."""
    monkeypatch.setattr(tester, "probe_all", lambda ts: {"TelegramWS1": None, "TelegramWS2": 0.2})
    assert tester.telegram_ws_alive() is True
    monkeypatch.setattr(tester, "probe_all", lambda ts: {"TelegramWS1": None, "TelegramWS2": None})
    assert tester.telegram_ws_alive() is False

def test_telegram_hint_offers_a_proxy_when_ws_is_alive():
    msg = tester.telegram_hint(False, True, True)
    assert msg and "tg-ws-proxy" in msg and "не обязательно" in msg
    assert "нужен VPN" in tester.telegram_hint(False, True, False)     # и прокси-путь закрыт
    assert "ни сайт, ни серверы" in tester.telegram_hint(False, False, None)
    assert "нужен прокси или VPN" in tester.telegram_hint(False, True, None)
    assert tester.telegram_hint(True, True, True) is None               # приложение работает: молчим


def test_quick_check_custom_and_hidden_checks(tmp_path, monkeypatch):
    """«Настроить проверки»: свой адрес становится плашкой, скрытая встроенная исчезает, битый адрес - нет."""
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    monkeypatch.setattr(tester, "egress_ip", lambda: "1.2.3.4")
    monkeypatch.setattr(tester, "load_targets", lambda: [tester.Target("DiscordMain", "https://x")])
    settings.save_settings(checks={"hidden": ["Telegram (веб)"], "custom": [
        {"name": "Мой сайт", "url": "https://example.com"},
        {"name": "Плохой", "url": "ftp://example.com"},
    ]})
    seen = []
    def probe_all(ts):
        seen.extend(t.key for t in ts)
        return {t.key: (None if t.key.endswith("Мой сайт") else 0.1) for t in ts}
    monkeypatch.setattr(tester, "probe_all", probe_all)
    monkeypatch.setattr(tester.time, "sleep", lambda s: None)
    r = tester.quick_check()
    assert "Telegram (веб)" not in r and "Telegram (приложение)" in r   # скрыли только веб
    assert r["Мой сайт"] is False                                        # свой адрес проверен и не ответил
    assert "ftp://example.com" not in seen and "Плохой" not in r         # чужой протокол отброшен

def test_hidden_builtin_check_is_not_even_probed(tmp_path, monkeypatch):
    """Скрытая плашка не только не показывается: её адреса вообще не проверяются (экономия и точность)."""
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    monkeypatch.setattr(tester, "egress_ip", lambda: "1.2.3.4")
    monkeypatch.setattr(tester, "load_targets", lambda: [tester.Target("DiscordMain", "https://x"),
                                                         tester.Target("DiscordGateway", "https://y")])
    settings.save_settings(checks={"hidden": ["Discord"], "custom": []})
    seen = []
    def probe_all(ts):
        seen.extend(t.key for t in ts)
        return {t.key: 0.1 for t in ts}
    monkeypatch.setattr(tester, "probe_all", probe_all)
    monkeypatch.setattr(tester.time, "sleep", lambda s: None)
    r = tester.quick_check()
    assert "Discord" not in r
    assert "DiscordMain" not in seen and "DiscordGateway" not in seen  # цели скрытой проверки не проверялись

def test_hidden_speed_check_is_not_probed(tmp_path, monkeypatch):
    """Скрытая «Скорость YouTube» не тратит трафик даже в фоновом прогоне с образцом скорости."""
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    monkeypatch.setattr(tester, "egress_ip", lambda: "1.2.3.4")
    monkeypatch.setattr(tester, "load_targets", lambda: [])
    settings.save_settings(checks={"hidden": ["Скорость YouTube"], "custom": []})
    seen = []
    def probe_all(ts):
        seen.extend(t.key for t in ts)
        return {t.key: 0.1 for t in ts}
    monkeypatch.setattr(tester, "probe_all", probe_all)
    monkeypatch.setattr(tester.time, "sleep", lambda s: None)
    r = tester.quick_check(light=True, speed=True)
    assert "YouTubeSpeedLight" not in seen and "Скорость YouTube" not in r

def test_valid_target_checks_the_port():
    assert tester.valid_target("https://example.com") and tester.valid_target("tcp://example.com:443")
    assert not tester.valid_target("tcp://example.com:0") and not tester.valid_target("tcp://example.com:99999")
    assert not tester.valid_target("ftp://example.com") and not tester.valid_target("tcp://example.com")

def test_checks_config_ignores_broken_settings(tmp_path, monkeypatch):
    """Ручная правка settings.json не должна ронять окно: мусор в checks отбрасывается."""
    settings.save_settings(checks="не словарь")
    assert tester.checks_config() == ([], [])
    settings.save_settings(checks={"hidden": ["Нет такой", 5], "custom": [{"name": "Discord", "url": "https://x"},
                                                                          "junk", {"name": "X", "url": "ftp://y"}]})
    hidden, custom = tester.checks_config()
    assert hidden == [] and custom == []  # имя встроенной проверки и чужой протокол не проходят

def test_telegram_targets_are_checked_with_and_without_the_option(tmp_path, monkeypatch):
    """Web, the t.me site and two data centres: the app talks to them directly, so this is its own answer."""
    monkeypatch.setattr(paths, "VENDOR", tmp_path)
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    (tmp_path / "utils").mkdir()
    (tmp_path / "utils" / "targets.txt").write_text('DiscordMain = "https://discord.com"\n', encoding="utf-8")
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    monkeypatch.setattr(tester, "egress_ip", lambda: "1.2.3.4")
    seen = []
    def probe_all(ts):
        seen.extend(t.key for t in ts)
        return {t.key: 0.1 for t in ts}
    monkeypatch.setattr(tester, "probe_all", probe_all)
    r = tester.quick_check()
    assert r["Telegram (веб)"] is True and r["Telegram (приложение)"] is True
    assert {"TelegramWeb", "TelegramDC2", "TelegramDC4"} <= set(seen)
    settings.save_settings(telegram=True)
    seen.clear()
    tester.quick_check()
    assert seen.count("TelegramDC2") == 1              # in load_targets and not added twice

def test_auto_pick_keeps_current_unless_clearly_better(tmp_path, monkeypatch):
    tester = _fake_pick_env(monkeypatch, tmp_path, baseline_ok=3)
    settings.save_settings(strategy={"base": "ALT11", "picks": {}})
    keys = [f"T{i}" for i in range(10)]
    def fake_test(runner, s, targets, warmup=0):  # EXP passes 1 more probe than everyone else: noise level
        ok = 9 if s.name == "EXP" else 8
        return {k: (0.1 if i < ok else None) for i, k in enumerate(keys)}
    monkeypatch.setattr(tester, "test_strategy", fake_test)
    logs = []
    assert tester.auto_pick(logs.append) == {"base": "ALT11", "picks": {}}
    assert any("оставляю текущую" in m for m in logs)
    lp = settings.load_settings()["last_pick"]
    assert lp["before"] == lp["score"] and lp["time"] > 0 and "services" in lp   # summary data for the GUI


def test_test_strategy_uses_the_same_game_flags_as_a_normal_start(tmp_path, monkeypatch):
    """Подбор проверяет ту же конфигурацию, что потом запустит окно: флаги игр и skip-адреса."""
    settings.save_settings(game_tcp=True, game_udp=False, auto_hostlist=False,
                           nocapture={"off.exe": ["9.9.9.9"]})
    class R:
        running = True
        def __init__(self):
            self.started = None
            self.stopped = False
        def start(self, s, *a, **kw):
            self.started = (s, a, kw)
        def stop(self):
            self.stopped = True
    r = R()
    monkeypatch.setattr(tester, "probe_all", lambda ts: {t.key: 0.1 for t in ts})
    monkeypatch.setattr(tester.time, "sleep", lambda s: None)
    s = object()
    res = tester.test_strategy(r, s, [tester.Target("T", "https://x")], warmup=0)
    assert res == {"T": 0.1} and r.stopped
    assert r.started == (s, (True, False, False, {"9.9.9.9"}), {})


def test_fast_targets_take_one_per_group_without_speed_and_video(monkeypatch):
    monkeypatch.setattr(tester, "target_group", lambda t: t.group or t.key)
    targets = [
        tester.Target("D1", "https://d1", group="g1"), tester.Target("D2", "https://d2", group="g1"),
        tester.Target("YouTubeSpeed", "speed://youtube", group="g2"),
        tester.Target("YouTubeVideo", "ytcdn://", group="g2"),
        tester.Target("TelegramDC2", "tcp://1.2.3.4:443", group="g3"),
    ]
    got = tester.fast_targets(targets)
    assert {t.key for t in got} == {"D1", "TelegramDC2"}


def test_test_strategy_retries_one_dll_initialization_failure(monkeypatch):
    class R:
        running = False
        def __init__(self):
            self.attempts = 0
        def start(self, *a, **k):
            self.attempts += 1
            self.running = self.attempts == 2
        def exit_code(self):
            return 0xC0000142 if self.attempts == 1 else None
        def stop(self):
            self.running = False
    r = R()
    monkeypatch.setattr(tester, "probe_all", lambda ts: {t.key: 0.1 for t in ts})
    monkeypatch.setattr(tester.time, "sleep", lambda s: None)
    assert tester.test_strategy(r, object(), [tester.Target("T", "https://x")], warmup=0) == {"T": 0.1}
    assert r.attempts == 2


def test_auto_pick_two_phases_and_readable_score(tmp_path, monkeypatch):
    from types import SimpleNamespace
    tester = _fake_pick_env(monkeypatch, tmp_path, baseline_ok=2)
    targets = [
        tester.Target("T0", "https://x0", group="G1"), tester.Target("T1", "https://x1", group="G1"),
        tester.Target("T2", "https://x2", group="G2"), tester.Target("T3", "https://x3", group="G2"),
        tester.Target("T4", "https://x4", group="G3"),
        tester.Target("TelegramWeb", "https://web.telegram.org", group="G4"),
        tester.Target("TelegramDC2", "tcp://149.154.167.50:443", group="G4"),
    ]
    monkeypatch.setattr(tester, "load_targets", lambda *a, **k: targets)
    monkeypatch.setattr(tester, "target_group", lambda t: t.group or t.key)
    all_s = [SimpleNamespace(name=f"S{i}") for i in range(5)]
    from app import engine as enginemod
    monkeypatch.setattr(enginemod, "strategies_for", lambda eng: all_s)
    calls = []
    def fake_test(runner, s, ts, warmup=0):
        calls.append((s.name, len(ts)))
        return {t.key: (0.1 if not t.key.startswith("TelegramDC") else None) for t in ts}
    monkeypatch.setattr(tester, "test_strategy", fake_test)
    tester._auto_pick(lambda m: None, lambda: False, "zapret1")
    # 5 стратегий на быстром проходе (по цели из группы), затем не больше 3*ROUNDS полных прогонов
    assert sum(1 for _name, n in calls if n == 4) == 5
    assert sum(1 for _name, n in calls if n == len(targets)) == 3 * tester.ROUNDS
    lp = settings.load_settings()["last_pick"]
    assert lp["bypass_total"] == 5 * tester.ROUNDS and lp["bypass_score"] == 5 * tester.ROUNDS
    assert lp["telegram"]["total"] == 2 * tester.ROUNDS
    assert lp["telegram"]["needs_vpn"] is True
    hist = settings.load_settings()["pick_history"]
    assert len(hist) == 1 and hist[0]["why"] and hist[0]["candidates"]
    assert hist[0]["telegram"]["needs_vpn"] is True

def test_video_cdn_probe(monkeypatch):
    import sys
    import types
    fake = types.SimpleNamespace(get=lambda url, **k: types.SimpleNamespace(
        text="109.1.2.3 => comstar-bka2 (109.252.16.0/21)\n"))
    monkeypatch.setitem(sys.modules, "curl_cffi", types.SimpleNamespace(requests=fake))
    monkeypatch.setitem(sys.modules, "curl_cffi.requests", fake)
    seen = []
    monkeypatch.setattr(tester, "fetch", lambda url, *a, **k: (seen.append(url), (204, url, 0))[1])
    monkeypatch.setattr(tester, "_CDN_NODE", None)
    assert tester.probe(tester.Target("YouTubeVideo", "ytcdn://")) is not None
    assert seen == ["https://rr1---comstar-bka2.googlevideo.com/generate_204"]
    assert "109.1.2.3" not in repr(vars(tester).get("_CDN_NODE"))      # the user's IP is not kept
    monkeypatch.setattr(tester, "fetch", lambda *a, **k: (_ for _ in ()).throw(OSError("reset")))
    assert tester.probe(tester.Target("YouTubeVideo", "ytcdn://")) is None and tester._CDN_NODE is None

def test_game_ip_burst_does_not_delay_the_ipset(tmp_path, monkeypatch):
    """New servers in a login burst: the first one sets the write deadline, the rest don't push it back."""
    monkeypatch.setattr(paths, "DATA", tmp_path)
    monkeypatch.setattr(paths, "LISTS", tmp_path / "lists")
    settings._cache = None
    w = gamewatch.GameWatcher(lambda: None, log=lambda m: None)
    try:
        exe = "game.exe"
        monkeypatch.setattr(w, "_proc", lambda pid: (exe, rf"D:\steamapps\common\G\{exe}"))
        monkeypatch.setattr(w, "_pool", type("P", (), {"submit": lambda *a, **k: None, "shutdown": lambda *a, **k: None})())
        w._process([(1, "9.9.9.10", 27015, 17)])
        first = w._pending_since
        w._process([(1, "9.9.9.11", 27015, 17)])
        assert first and w._pending_since == first
        assert gamewatch.DEBOUNCE + gamewatch.FAST_INTERVAL <= 1.0
    finally:
        w.stop()

def test_targets_fallback_and_bind_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "VENDOR", tmp_path)                      # upstream dropped utils/targets.txt
    assert {"DiscordMain", "YouTubeWeb"} <= {t.key for t in tester.load_targets()}
    def boom(*a):
        tester.BIND = "192.168.1.5"
        raise RuntimeError("pick failed")
    monkeypatch.setattr(tester, "_auto_pick", boom)
    with pytest.raises(RuntimeError):
        tester.auto_pick()
    assert tester.BIND is None

def test_fetch_freeze_after_16k_is_a_failure(monkeypatch):
    import sys
    import types
    class Sess:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, content_callback, **k):
            content_callback(b"x" * 16384)                     # DPI lets the first 16 KB through...
            raise TimeoutError("operation timed out")          # ...then the session freezes
    fake = types.ModuleType("curl_cffi")
    fake.requests = types.SimpleNamespace(Session=Sess)
    monkeypatch.setitem(sys.modules, "curl_cffi", fake)
    with pytest.raises(TimeoutError):
        tester.fetch("https://x", tester.READ_BYTES, 5)
    assert tester.probe(tester.Target("YouTubeWeb", "https://x")) is None


def test_fetch_deadline_is_failure_not_enough_bytes(monkeypatch):
    import sys
    import types
    class Sess:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, content_callback, **k):
            content_callback(b"x" * 10)
            return types.SimpleNamespace(status_code=200, url=url)
    fake = types.ModuleType("curl_cffi")
    fake.requests = types.SimpleNamespace(Session=Sess)
    monkeypatch.setitem(sys.modules, "curl_cffi", fake)
    with pytest.raises(tester._Deadline):
        tester.fetch("https://x", 1000, -1)  # срок истёк: нельзя вернуть успех 200

def test_ipset_hosts_are_scored_for_the_ipset_profile(tmp_path, monkeypatch):
    import socket
    monkeypatch.setattr(paths, "LISTS", tmp_path)
    monkeypatch.setattr(paths, "DATA", tmp_path)
    settings._cache = None
    (tmp_path / "ipset-all.txt").write_text("151.101.0.0/16\n", encoding="utf-8")
    monkeypatch.setattr(tester, "_domains", lambda name: set())
    ips = {"fastly.example": "151.101.1.1", "other.example": "5.5.5.5"}
    monkeypatch.setattr(socket, "gethostbyname", lambda h: ips[h])
    assert tester.target_group(tester.Target("F", "https://fastly.example")) == "tcp:80,443,8443:ipset-all"
    assert tester.target_group(tester.Target("O", "https://other.example")) == "tcp:80,443:list-general"

def test_ipset_ranges_are_merged_and_searched_by_bisect(tmp_path, monkeypatch):
    import socket
    monkeypatch.setattr(paths, "LISTS", tmp_path)
    (tmp_path / "ipset-all.txt").write_text("10.0.0.0/24\n10.0.0.128/25\n192.168.0.0/16\n203.0.113.7\n",
                                            encoding="utf-8")
    ips = {"a": "10.0.0.200", "b": "192.168.5.5", "c": "203.0.113.7", "d": "8.8.8.8"}
    monkeypatch.setattr(socket, "gethostbyname", lambda h: ips[h])
    assert tester._in_ipset_all("a") and tester._in_ipset_all("b") and tester._in_ipset_all("c")
    assert tester._in_ipset_all("d") is False
    starts, ends = tester._ipset_cache[1], tester._ipset_cache[2]
    assert len(starts) == 3 and starts == sorted(starts)  # 10.0.0.0/24 + 10.0.0.128/25 слились в один
    assert (starts[0], ends[0]) == (int(__import__("ipaddress").IPv4Address("10.0.0.0")),
                                   int(__import__("ipaddress").IPv4Address("10.0.0.255")))

def test_auto_pick_stops_on_forged_dns(monkeypatch):
    """На подменённом DNS подбор не начинается: иначе стратегия выбирается случайно."""
    from app import diag
    monkeypatch.setattr(diag, "dns_poisoned", lambda: ["www.youtube.com"])
    started = []
    monkeypatch.setattr(tester, "_auto_pick", lambda *a: started.append(1) or {})
    logs = []
    assert tester.auto_pick(logs.append) == {}
    assert tester.blocked_reason() == "dns" and not started
    assert any("Подбор отменён" in m for m in logs)


def test_auto_pick_can_ignore_dns(monkeypatch):
    from app import diag
    monkeypatch.setattr(diag, "dns_poisoned", lambda: ["ya.ru"])
    monkeypatch.setattr(tester, "_auto_pick", lambda *a: {"base": "ALT8"})
    assert tester.auto_pick(lambda m: None, ignore_dns=True) == {"base": "ALT8"}
    assert tester.blocked_reason() is None


def test_pick_restores_auto_hostlist(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "LISTS", tmp_path)
    (tmp_path / "list-auto.txt").write_text("good.example\n", encoding="utf-8")
    def pick(*a):
        (tmp_path / "list-auto.txt").write_text("good.example\nbroken-by-candidate.example\n", encoding="utf-8")
        return {}
    monkeypatch.setattr(tester, "_auto_pick", pick)
    tester.auto_pick()
    assert (tmp_path / "list-auto.txt").read_text(encoding="utf-8") == "good.example\n"

def test_rolled_back_servers_are_banned_for_a_while():
    now = time.time()
    s = {"games_bad_ips": ["1.1.1.1", "2.2.2.2", "3.3.3.3"],
         "games_bad_time": {"1.1.1.1": now - 3600, "2.2.2.2": now - 10 * 86400}}
    assert gamewatch.active_bans(s) == {"1.1.1.1"}         # old and untimed bans expire


def test_load_targets_falls_back_when_file_is_empty_or_broken(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "VENDOR", tmp_path)
    (tmp_path / "utils").mkdir()
    for body in ("", "garbage without targets\n"):
        (tmp_path / "utils" / "targets.txt").write_text(body, encoding="utf-8")
        got = {t.key for t in tester.load_targets()}
        assert {"DiscordMain", "YouTubeWeb"} <= got


def test_auto_pick_does_not_save_a_winner_with_zero_successes(tmp_path, monkeypatch):
    tester = _fake_pick_env(monkeypatch, tmp_path, baseline_ok=3)
    from app import engine as enginemod
    from app import strategies
    only = strategies.Strategy("ONLY", "80,443", "443", [strategies.Profile(["--filter-tcp=80,443"])])
    monkeypatch.setattr(enginemod, "strategies_for", lambda eng: [only])
    keys = [f"T{i}" for i in range(10)]
    calls = []

    def fake_test(runner, s, targets, warmup=0):
        calls.append(s.name)
        return {k: (0.1 if len(calls) == 1 else None) for k in keys}

    monkeypatch.setattr(tester, "test_strategy", fake_test)
    settings.save_settings(strategy={"base": "ALT12", "picks": {}})
    logs = []
    assert tester.auto_pick(logs.append) == {}
    assert any("0 успехов" in m for m in logs)
    got = settings.load_settings()
    assert got["strategy"] == {"base": "ALT12", "picks": {}}
    assert "last_pick" not in got


def test_auto_pick_current_with_vanished_pick_still_competes(tmp_path, monkeypatch):
    tester = _fake_pick_env(monkeypatch, tmp_path, baseline_ok=3)
    current = {"base": "ALT12", "picks": {"tcp:443:list-google": "GONE"}}
    settings.save_settings(strategy=current)
    keys = [f"T{i}" for i in range(10)]

    def fake_test(runner, s, targets, warmup=0):
        ok = 10 if s.name in ("current", "ALT12") else 8
        return {k: (0.1 if i < ok else None) for i, k in enumerate(keys)}

    monkeypatch.setattr(tester, "test_strategy", fake_test)
    logs = []
    assert tester.auto_pick(logs.append) == current
    assert any("оставляю текущую" in m for m in logs)


def test_auto_pick_engine2_syncs_lists_before_target_groups(tmp_path, monkeypatch):
    from app import engine as enginemod
    from app import engine2, strategies2
    monkeypatch.setattr(paths, "DATA", tmp_path)
    monkeypatch.setattr(paths, "LISTS", tmp_path / "lists")
    (tmp_path / "lists").mkdir()
    settings._cache = None
    settings.save_settings(engine="flowseal2", strategy={"base": "A", "picks": {}}, mix_flowseal2=True)
    root = tmp_path / "engine2"
    (root / "lists").mkdir(parents=True)
    monkeypatch.setattr(engine2, "root", lambda: root)
    synced = []

    def sync(src=None):
        synced.append(src)
        (tmp_path / "lists" / "list-google.txt").write_text("google.com\n", encoding="utf-8")

    monkeypatch.setattr(paths, "sync_lists", sync)
    seen = {}

    def group(t):
        seen["lists"] = (tmp_path / "lists" / "list-google.txt").exists()
        return "tcp:443:list-google"

    monkeypatch.setattr(tester, "target_group", group)
    monkeypatch.setattr(tester, "load_targets", lambda *a, **k: [tester.Target("T", "https://x")])
    monkeypatch.setattr(tester, "Runner", lambda eng: type("R", (), {"stop": lambda self: None})())
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    monkeypatch.setattr(tester, "probe_all", lambda ts: {"T": 0.1})
    monkeypatch.setattr(tester, "test_strategy", lambda runner, s, ts: {"T": 0.1})
    a = strategies2.Strategy2("A", "443", "443", [])
    monkeypatch.setattr(enginemod, "strategies_for", lambda eng: [a])
    tester._auto_pick(lambda m: None, lambda: False, "flowseal2")
    assert synced == [root / "lists"]
    assert seen["lists"]  # список 2.0.0 уже синхронизирован, когда считаются группы


def test_auto_pick_engine2_incompatible_mix_is_not_fatal(tmp_path, monkeypatch):
    from app import engine as enginemod
    from app import strategies2
    monkeypatch.setattr(paths, "DATA", tmp_path)
    monkeypatch.setattr(paths, "LISTS", tmp_path / "lists")
    (tmp_path / "lists").mkdir()
    settings._cache = None
    settings.save_settings(engine="flowseal2", strategy={"base": "A", "picks": {}}, mix_flowseal2=True)
    targets = [tester.Target(f"T{i}", f"https://x{i}", group="G1" if i < 4 else "G2") for i in range(6)]
    monkeypatch.setattr(tester, "load_targets", lambda *a, **k: targets)
    monkeypatch.setattr(tester, "Runner", lambda eng: type("R", (), {"stop": lambda self: None})())
    monkeypatch.setattr(tester, "vpn_active", lambda: None)
    monkeypatch.setattr(tester, "probe_all",
                        lambda ts: {t.key: (0.1 if t.key == "T0" else None) for t in ts})

    def fake_test(runner, s, targets, warmup=0):
        passed = {"A": {"T0", "T4", "T5"}, "B": {"T0", "T1", "T2", "T3"}}[s.name]
        return {t.key: (0.1 if t.key in passed else None) for t in targets}

    monkeypatch.setattr(tester, "test_strategy", fake_test)
    a = strategies2.Strategy2("A", "443", "443", [])
    b = strategies2.Strategy2("B", "443", "443", [])
    monkeypatch.setattr(enginemod, "strategies_for", lambda eng: [a, b])
    monkeypatch.setattr(strategies2, "mix", lambda *a, **k: (_ for _ in ()).throw(ValueError("конфликт blob")))
    logs = []
    out = tester._auto_pick(logs.append, lambda: False, "flowseal2")
    assert out["base"] == "B" and out["picks"] == {}
    assert any("не собрана" in m and "конфликт blob" in m for m in logs)


def test_chosen_strategy_2x_incompatible_mix_falls_back_to_base(tmp_path, monkeypatch):
    from app import strategies2
    from app.strategies import Profile
    base = strategies2.Strategy2("B", "443", "443", [
        Profile(["--blob=zero4:0x00000000", "--template=i"]),
        Profile(["--filter-tcp=443", "--hostlist=list-google.txt", "--lua-desync=fake:blob=zero4"]),
    ])
    other = strategies2.Strategy2("C", "443", "443", [
        Profile(["--blob=zero4:0x0F", "--template=i"]),
        Profile(["--filter-tcp=443", "--hostlist=list-google.txt", "--lua-desync=fake:blob=zero4"]),
    ])
    settings.save_settings(engine="flowseal2", strategy={"base": "B", "picks": {"tcp:443:list-google": "C"}})
    monkeypatch.setattr(strategies2, "load_all", lambda: [base, other])
    assert tester.chosen_strategy() is base


def test_telegram_ipset_targets_are_grouped_with_ipset_profiles(tmp_path, monkeypatch):
    import socket
    monkeypatch.setattr(paths, "LISTS", tmp_path)
    monkeypatch.setattr(tester, "_domains", lambda name: set())
    (tmp_path / "ipset-telegram.txt").write_text("149.154.167.0/24\n", encoding="utf-8")
    monkeypatch.setattr(socket, "gethostbyname", lambda h: "149.154.167.50")
    assert (tester.target_group(tester.Target("TelegramDC2", "tcp://149.154.167.50:443"))
            == "tcp:80,443,8443:ipset-all")
