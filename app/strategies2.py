"""Flowseal 2.x strategies: winws2.exe + Lua files.

Формат 2.0.0 отличается от 1.x: другой exe, Lua-профили, переменные %LUA% и %YoutubeWS*%,
фильтр захвата называется --wf-tcp-out/--wf-udp-out. Разбор отдельный, чтобы старый движок
и его пресеты не менялись."""
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from . import paths, strategies
from .strategies import GAME_OFF, Profile

ENGINE = "flowseal2"

# режимы YouTube WS из service.bat 2.0.0: (действия профиля, дополнительный blob)
_WS_MODES: dict[str, tuple[str, str]] = {
    "ws-fake": ("--lua-desync=fake:blob=gz:tcp_seq=-10000:tcp_ack=-66000:ip_id=zero:repeats=5 "
                "--lua-desync=multidisorder:pos=1,midsld:ip_id=zero", "--blob=gz:0x00000000"),
    "ws-disorder": ("--lua-desync=multidisorder:pos=1,midsld-1:ip_id=zero", ""),
    "ws-disorder2": ("--lua-desync=multidisorder:pos=1,sld+2,midsld+2,endhost-3:ip_id=zero", ""),
}
_WS_DEFAULT = "ws-disorder"


def youtube_ws_mode(root: Path) -> str:
    """Режим из utils/youtube_ws.enabled; как в service.bat, без файла включён ws-disorder."""
    try:
        text = (root / "utils" / "youtube_ws.enabled").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return _WS_DEFAULT
    for line in text.splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name.strip().lower() == "mode":
            mode = value.strip().lower()
            return mode if mode in _WS_MODES else ("disabled" if mode == "disabled" else _WS_DEFAULT)
    return _WS_DEFAULT


def youtube_ws_options(root: Path) -> list[str]:
    """--wf-tcp-empty и Lua wssize, как %YoutubeWSOptions% в 2.0.0."""
    mode = youtube_ws_mode(root)
    if mode == "disabled":
        return []
    out = ["--wf-tcp-empty=1", "--ipcache-hostname=1",
           f"--lua-init=@{root / 'lua' / 'wssize-compensate.lua'}",
           f"--lua-init=@{root / 'lua' / 'wssize-retry.lua'}"]
    extra = _WS_MODES[mode][1]
    return out + (extra.split() if extra else [])


def youtube_ws_profile(root: Path) -> list[str]:
    """Профиль googlevideo, который service.bat подставляет как %YoutubeWSProfile%."""
    mode = youtube_ws_mode(root)
    if mode == "disabled":
        return []
    actions = _WS_MODES[mode][0]
    text = ("--name=GooglevideoWS --filter-tcp=443 --hostlist-domains=googlevideo.com --payload=all "
            "--in-range=-s1 --lua-desync=wssize_first_retry --lua-desync=wssize_compensate --in-range=x "
            "--lua-desync=wssize:wsize=1:scale=1 --payload=tls_client_hello " + actions + " --new")
    return shlex.split(text)


@dataclass
class Strategy2:
    name: str
    wf_tcp: str
    wf_udp: str
    profiles: list[Profile] = field(default_factory=list)

    def argv(self, game_tcp: bool = False, game_udp: bool = False, auto_hostlist: bool = False) -> list[str]:
        """auto_hostlist не поддержан: в 2.0.0 нет профиля --hostlist-auto, и подмешивать его нельзя."""
        from . import engine2
        root = engine2.root()
        if root is None:
            raise ValueError("Flowseal 2.0.0 не установлен")
        gt, gu = strategies.game_ports()
        subs = {
            "%BIN%": str(root / "bin") + "\\",
            "%LISTS%": str(paths.LISTS) + "\\",
            "%LUA%": str(root / "lua") + "\\",
            "%GameFilterTCP%": gt if game_tcp else GAME_OFF,
            "%GameFilterUDP%": gu if game_udp else GAME_OFF,
        }

        def sub(s: str) -> str:
            for k, v in subs.items():
                s = s.replace(k, v)
            return s.replace('"', "")

        ws_options = youtube_ws_options(root)
        ws_profile = youtube_ws_profile(root)
        out = [str(root / "bin" / "winws2.exe"), f"--wf-tcp-out={sub(self.wf_tcp)}",
               f"--wf-udp-out={sub(self.wf_udp)}"]
        vpn_added = False
        for i, p in enumerate(self.profiles):
            if i:
                out.append("--new")
            args: list[str] = []
            for a in p.args:
                if a == "%YoutubeWSOptions%":
                    args += ws_options
                elif a == "%YoutubeWSProfile%":
                    # %YoutubeWSProfile% - это целый профиль GooglevideoWS, и он заканчивается --new:
                    # без разделителя он склеивается со следующим профилем (Domain Quic) и не работает.
                    args += ws_profile
                else:
                    args.append(sub(a))
            # VPN never desyncs. winws2 не даёт зарегистрировать один и тот же --ipset-exclude дважды,
            # поэтому добавляем его один раз: первый профиль это --template=i, его наследуют --import=i.
            vpn = f"--ipset-exclude={paths.LISTS / 'ipset-exclude-vpn.txt'}"
            if not vpn_added and vpn not in args:
                args.append(vpn)
                vpn_added = True
            if "ipset-all" in p.group:
                args.insert(1, f"--ipset={paths.LISTS / 'ipset-games.txt'}")
                if p.group != "udp:game:ipset-all":  # Telegram calls must not get the game UDP fakes
                    args.insert(1, f"--ipset={paths.LISTS / 'ipset-telegram.txt'}")
                args.append(f"--ipset-exclude={paths.LISTS / 'ipset-exclude-games.txt'}")
                if any(a.startswith("--filter-tcp") for a in args):  # Steam client link shares SDR nets
                    args.append(f"--ipset-exclude={paths.LISTS / 'ipset-exclude-steam.txt'}")
            out += args
        left = sorted({v for a in out for v in re.findall(r"%[\w~]+%", a)})
        if left:
            raise ValueError(f"{self.name}: unknown variables {left}")
        return out


def _merge_wf(a: str, b: str) -> str:
    """Объединить порты захвата: профиль из другой стратегии может требовать своих."""
    if not a or a == GAME_OFF:
        return b or a
    if not b or b == GAME_OFF:
        return a
    parts: list[str] = []
    for value in (a, b):
        for part in value.split(","):
            part = part.strip()
            if part and part not in parts:
                parts.append(part)
    return ",".join(parts)


def mix(name: str, picks: dict[str, Strategy2], base: Strategy2) -> Strategy2:
    """Собрать 2.0.0 из base, заменив уникальные профили групп на профили из picks[group].

    Профили шаблонов (--template) и группы, которые встречаются несколько раз, не трогаем:
    иначе winws2 получает два --template=i или два одинаковых blob. Это эвристика, поэтому
    результат всё равно проверяется через winws2 --dry-run."""
    def blob_defs(args: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for a in args:
            if a.startswith("--blob="):
                bname, sep, data = a[len("--blob="):].partition(":")
                if sep and bname:
                    out[bname] = data
        return out

    def blob_uses(args: list[str]) -> set[str]:
        out: set[str] = set()
        for a in args:
            if not a.startswith("--blob="):
                out.update(re.findall(r"(?:^|:)blob=([A-Za-z0-9_.-]+)", a))
        return out

    def lua_inits(args: list[str]) -> list[str]:
        return [a for a in args if a.startswith("--lua-init=")]

    def inline_lua(args: list[str]) -> dict[str, str]:
        """--lua-init=NAME=CODE задаёт глобальную переменную Lua (например zero256)."""
        out: dict[str, str] = {}
        for a in lua_inits(args):
            value = a[len("--lua-init="):]
            if value.startswith("@"):
                continue
            gname, sep, _ = value.partition("=")
            if sep and gname:
                out[gname] = a
        return out

    profiles: list[Profile] = []
    wf_tcp, wf_udp = base.wf_tcp, base.wf_udp
    base_count: dict[str, int] = {}
    for p in base.profiles:
        base_count[p.group] = base_count.get(p.group, 0) + 1
    base_global = base.profiles[0].args if base.profiles else []
    base_blobs = blob_defs(base_global)
    base_lua = set(lua_inits(base_global))
    base_inline = inline_lua(base_global)
    add_blobs: dict[str, str] = {}
    add_lua: list[str] = []
    add_inline: dict[str, str] = {}
    for p in base.profiles:
        src = picks.get(p.group)
        candidates = [q for q in src.profiles if q.group == p.group] if src else []
        alt = None
        if (base_count[p.group] == 1 and len(candidates) == 1
                and not any(a.startswith("--template=") for a in p.args)
                and not any(a.startswith("--template=") for a in candidates[0].args)):
            alt = candidates[0]
        if alt is not None and src is not None:
            wf_tcp, wf_udp = _merge_wf(wf_tcp, src.wf_tcp), _merge_wf(wf_udp, src.wf_udp)
            profiles.append(alt)
            # Глобальные определения профиля-источника: blob можно объявить в его преамбуле, а lua-init
            # подключить файл/переменную. Без них перенесённый профиль падает при разборе winws2.
            src_global = src.profiles[0].args if src.profiles else []
            src_blobs = blob_defs(src_global)
            for bname in sorted(blob_uses(alt.args) & set(src_blobs)):
                value = src_blobs[bname]
                if bname in base_blobs:
                    if base_blobs[bname] != value:
                        raise ValueError(f"{name}: --blob={bname} в основе ({base_blobs[bname]}) и в профиле "
                                         f"{p.group} ({value}) разный: комбинация несовместима")
                elif bname in add_blobs:
                    if add_blobs[bname] != value:
                        raise ValueError(f"{name}: --blob={bname} у выбранных профилей разный: "
                                         "комбинация несовместима")
                else:
                    add_blobs[bname] = value
            for a in lua_inits(src_global):
                if a in base_lua:
                    continue
                for gname in inline_lua([a]):
                    if gname in add_inline and add_inline[gname] != a:
                        raise ValueError(f"{name}: --lua-init={gname} у выбранных профилей разный: "
                                         "комбинация несовместима")
                    if gname in base_inline and base_inline[gname] != a:
                        raise ValueError(f"{name}: --lua-init={gname} в основе и в профиле {p.group} разный: "
                                         "комбинация несовместима")
                    add_inline[gname] = a
                if a not in add_lua:
                    add_lua.append(a)
        else:
            profiles.append(p)
    if add_blobs or add_lua:
        blob_args = [f"--blob={bname}:{value}" for bname, value in add_blobs.items()]
        if profiles:
            args = list(profiles[0].args)  # не правим профиль исходной стратегии
            template = next((i for i, a in enumerate(args) if a.startswith("--template=")), len(args))
            at = next((i for i, a in enumerate(args) if a.startswith("--lua-init=")), template)
            args[at:at] = blob_args
            template = next((i for i, a in enumerate(args) if a.startswith("--template=")), len(args))
            args[template:template] = add_lua
            profiles[0] = Profile(args)
        else:
            profiles.append(Profile(blob_args + add_lua))
    return Strategy2(name, wf_tcp, wf_udp, profiles)


def parse_bat(path: Path) -> Strategy2:
    text = path.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r"\^\s*\r?\n", " ", text)
    m = re.search(r'winws2\.exe"\s+(.*)', text)
    if not m:
        raise ValueError(f"no winws2 command in {path.name}")
    def _split(line: str) -> list[str]:
        """Кавычки держат пробелы, обратные слэши остаются как есть (Windows-пути)."""
        out, cur, quoted, have = [], [], False, False
        for c in line:
            if c == '"':
                quoted = not quoted
                have = True
            elif c.isspace() and not quoted:
                if have:
                    out.append("".join(cur))
                    cur, have = [], False
            else:
                cur.append(c)
                have = True
        if have:
            out.append("".join(cur))
        return out
    tokens = _split(m.group(1).replace("^!", "!"))
    wf_tcp = wf_udp = GAME_OFF
    profiles, cur = [], []
    for t in tokens:
        if t.startswith("--wf-tcp-out="):
            wf_tcp = t[len("--wf-tcp-out="):]
        elif t.startswith("--wf-udp-out="):
            wf_udp = t[len("--wf-udp-out="):]
        elif t.startswith("--wf-tcp="):  # на случай, если Flowseal вернёт старые имена
            wf_tcp = t[len("--wf-tcp="):]
        elif t.startswith("--wf-udp="):
            wf_udp = t[len("--wf-udp="):]
        elif t == "--new":
            profiles.append(Profile(cur))
            cur = []
        else:
            cur.append(t)
    if cur:
        profiles.append(Profile(cur))
    name = re.sub(r"^general\s*\(?|\)?$", "", path.stem) or "default"
    return Strategy2(name, wf_tcp, wf_udp, profiles)


_CACHE: tuple[tuple, list[Strategy2]] | None = None


def _stamp(root: Path) -> tuple:
    files = []
    for p in sorted(root.glob("general*.bat")):
        try:
            st = p.stat()
        except OSError:
            continue
        files.append((str(p), st.st_mtime_ns, st.st_size))
    return (str(root), *files)


def load_all(log=None) -> list[Strategy2]:
    """Strategies of the installed 2.0.0; a broken file is skipped, not fatal."""
    global _CACHE
    from . import engine2
    root = engine2.root()
    if root is None:
        return []
    stamp = _stamp(root)
    if _CACHE and _CACHE[0] == stamp:
        return list(_CACHE[1])
    out, skipped = [], set()
    for p in sorted(root.glob("general*.bat")):
        try:
            s = parse_bat(p)
            if not s.profiles or not any(a.startswith("--filter-") for pr in s.profiles for a in pr.args):
                raise ValueError("no profiles")
            s.argv()  # проверяет подстановки и неизвестные переменные
            out.append(s)
        except Exception as e:  # noqa: BLE001
            msg = f"стратегия 2.0.0 {p.name} пропущена: {e}"
            if log:
                log(msg)
            elif str(p) not in skipped:
                skipped.add(str(p))
                import logging
                logging.getLogger("zapretauto").warning(msg)
    _CACHE = (stamp, out)
    return list(out)
