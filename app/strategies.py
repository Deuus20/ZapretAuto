"""Parse upstream general*.bat into strategies made of `--new`-separated profiles."""
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from . import paths

GAME_OFF = "12"  # upstream uses a dummy port when the game filter is disabled
GAME_TCP = "1024-1934,1936-65535"  # game filter TCP minus RTMP (1935): desyncing it broke OBS streams (Flowseal 1.10.3)
GAME_UDP = "1024-65535"
PRESET_PREFIX = "свой: "  # a user preset sits in data/presets and is listed next to the upstream strategies
PRESET_MAX_BYTES = 256 * 1024  # a real general*.bat is 5-8 KB; bigger is not a preset
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_PORTS = re.compile(r"^\d{1,5}(-\d{1,5})?(,\d{1,5}(-\d{1,5})?)*$")
# пресет с форума это чужой файл, а его аргументы уходят в winws, который работает от администратора.
# Запрещены опции, которые пишут файлы или подменяют фильтр захвата: --debug=@файл открывает файл на
# запись и очищает его ещё при разборе аргументов, --hostlist-auto-debug дописывает, --pidfile пишет,
# --wf-save пишет, --wf-raw/--wf-raw-part заменяют фильтр целиком (и обходят исключения VPN и игр).
BANNED_PRESET_OPTS = frozenset({"debug", "pidfile", "hostlist-auto-debug", "wf-raw", "wf-raw-part", "wf-save"})
# опции, значение которых путь к файлу: даже без @ путь обязан вести в lists/ или bin/, иначе пресет
# читал бы любой файл (например --dpi-desync-fake-tls=@C:\Users\...\secret) от имени администратора
PATH_OPTS = frozenset({
    "hostlist", "hostlist-exclude", "hostlist-auto", "ipset", "ipset-exclude",
    "dpi-desync-fake-http", "dpi-desync-fake-tls", "dpi-desync-fake-quic", "dpi-desync-fake-wireguard",
    "dpi-desync-fake-dht", "dpi-desync-fake-discord", "dpi-desync-fake-stun", "dpi-desync-fake-syndata",
    "dpi-desync-fake-unknown", "dpi-desync-fake-unknown-udp", "dpi-desync-split-seqovl-pattern",
    "dpi-desync-fakedsplit-pattern", "dpi-desync-udplen-pattern",
})
def valid_ports(s: str) -> bool:
    """'1024-1934,1936-65535': ports 1..65535, ranges low-high, comma-separated (WinDivert/winws syntax)."""
    s = (s or "").replace(" ", "")
    if not _PORTS.match(s):
        return False
    for part in s.split(","):
        lo, _, hi = part.partition("-")
        lo, hi = int(lo), int(hi or lo)
        if not (1 <= lo <= hi <= 65535):
            return False
    return True
def game_ports() -> tuple[str, str]:
    """(TCP, UDP) ports of the game filter: the user's choice (settings game_ports_tcp/udp) or the defaults."""
    from .settings import load_settings
    st = load_settings()
    t, u = (st.get("game_ports_tcp") or "").replace(" ", ""), (st.get("game_ports_udp") or "").replace(" ", "")
    return (t if valid_ports(t) else GAME_TCP), (u if valid_ports(u) else GAME_UDP)


def _inside(p: str, roots: tuple[str, ...]) -> bool:
    """Лежит ли нормализованный путь внутри одного из корней (без учёта регистра на Windows)."""
    for root in roots:
        try:
            if os.path.commonpath([p, root]) == root:
                return True
        except ValueError:  # разные диски
            continue
    return False


_HEX = re.compile(r"^0x[0-9a-fA-F,]+$")


def _preset_file(value: str) -> str | None:
    """Какой файл читает опция: @файл, +N@файл или просто путь. None для hex-данных."""
    v = value.strip()
    if v.startswith("@"):  # @файл: имя может начинаться с 0x, это всё равно файл
        return v[1:]
    if v.startswith("+"):
        _, sep, rest = v.partition("@")
        return rest if sep else v
    return None if _HEX.match(v) else v  # --dpi-desync-fake-tls=0x16,0x03: данные, а не файл


def check_untrusted(args: list[str]) -> None:
    """Проверить аргументы чужого пресета: без записи файлов и без выхода за lists/ и bin/.

    Только для пресетов. Штатные general*.bat приходят из проверенного архива Flowseal и могут
    использовать любые опции winws, в том числе новые, поэтому их не ограничиваем.

    Проверка лексическая (abspath + общий префикс), без разыменования junction'ов: ссылку внутри
    data/lists может создать только тот, у кого уже есть запись в data, а от такого пользователя
    защищает не это, а проверка аргументов."""
    roots = tuple(os.path.normcase(os.path.abspath(r)) for r in (paths.LISTS, paths.BIN))
    for arg in args[1:]:
        if not arg.startswith("--"):
            raise ValueError(f"в пресете лишний аргумент: {arg[:80]}")
        name, sep, value = arg.partition("=")
        opt = name[2:].lower()
        if opt in BANNED_PRESET_OPTS:
            raise ValueError(f"в пресете запрещённая опция {name}: она может писать файлы от имени "
                             "администратора или подменить фильтр захвата")
        if not sep or not (value.startswith("@") or opt in PATH_OPTS):
            continue
        path = _preset_file(value)
        if path is None:
            continue
        p = Path(path)
        if not p.is_absolute():
            p = paths.BIN / p  # winws запускается с рабочим каталогом bin
        try:
            real = os.path.normcase(os.path.abspath(p))
        except (OSError, ValueError):
            raise ValueError(f"пресет ссылается на непроверяемый файл: {path[:120]}") from None
        if not _inside(real, roots):
            raise ValueError(f"пресет ссылается на файл вне папок lists и bin: {path[:120]}")
@dataclass
class Profile:
    args: list[str]
    def opt(self, name: str) -> list[str]:
        p = f"--{name}="
        return [a[len(p):] for a in self.args if a.startswith(p)]
    @property
    def group(self) -> str:
        """Target group key; profiles with equal keys are interchangeable when mixing."""
        proto = "tcp" if self.opt("filter-tcp") else "udp"
        ports = (self.opt("filter-tcp") or self.opt("filter-udp") or ["*"])[0]
        if "GameFilter" in ports:
            ports = "game"
        lists = sorted(Path(re.sub(r"%\w+%", "", v.strip('"'))).stem for k in ("hostlist", "ipset") for v in self.opt(k))
        lists = [ln for ln in lists if not ln.endswith("-user")]
        extra = self.opt("filter-l7") + self.opt("hostlist-domains")
        return ":".join([proto, ports, "+".join(lists + extra) or "any"])
class StrategyLike(Protocol):
    """Что нужно от стратегии остальным: имя, профили и argv(). Реализуют Strategy и strategies2.Strategy2."""
    name: str
    profiles: list
    def argv(self, game_tcp: bool = False, game_udp: bool = False, auto_hostlist: bool = False) -> list[str]: ...
@dataclass
class Strategy:
    name: str
    wf_tcp: str
    wf_udp: str
    profiles: list[Profile] = field(default_factory=list)
    path: Path | None = None  # файл-источник; у ручного микса его нет
    untrusted: bool = False  # пресет с форума: его argv проверяется, файлы только из lists/ и bin/
    def argv(self, game_tcp: bool = False, game_udp: bool = False, auto_hostlist: bool = False) -> list[str]:
        gt, gu = game_ports()
        subs = {
            "%BIN%": str(paths.BIN) + "\\",
            "%LISTS%": str(paths.LISTS) + "\\",
            "%GameFilterTCP%": gt if game_tcp else GAME_OFF,
            "%GameFilterUDP%": gu if game_udp else GAME_OFF,
        }
        def sub(s: str) -> str:
            for k, v in subs.items():
                s = s.replace(k, v)
            return s
        out = [str(paths.BIN / "winws.exe"), f"--wf-tcp={sub(self.wf_tcp)}", f"--wf-udp={sub(self.wf_udp)}"]
        auto_src = None
        for i, p in enumerate(self.profiles):
            if i:
                out.append("--new")
            args = [sub(a).replace('"', "") for a in p.args]
            args.append(f"--ipset-exclude={paths.LISTS / 'ipset-exclude-vpn.txt'}")  # never touch VPN tunnels
            if auto_hostlist and p.group == "tcp:80,443:list-general":
                auto_src = list(args)
            if "ipset-all" in p.group:  # route game ipset through every ipset profile (game ports + 80/443)
                args.insert(1, f"--ipset={paths.LISTS / 'ipset-games.txt'}")
                if p.group != "udp:game:ipset-all":  # Telegram calls must not get the game UDP fakes
                    args.insert(1, f"--ipset={paths.LISTS / 'ipset-telegram.txt'}")
                # games' own web/login servers (CloudFront, Cloudflare...) sit inside ipset-all's huge ranges;
                # desyncing them hung Wardogs at "logging in", gamewatch collects them here
                args.append(f"--ipset-exclude={paths.LISTS / 'ipset-exclude-games.txt'}")
                if any(a.startswith("--filter-tcp") for a in args):  # Steam's client link shares SDR games' nets
                    args.append(f"--ipset-exclude={paths.LISTS / 'ipset-exclude-steam.txt'}")
            out += args
        if auto_src:
            # winws adds domains whose connections fail (RST / retransmits) and desyncs them from then on. Its own
            # profile, last: a --hostlist-auto profile takes every 80/443 connection, so inside the general profile
            # it kept Cloudflare/AWS from the ipset-all profile below it, and the «16 KB» whitelist block (no RST,
            # the transfer just stalls) hung Wardogs' Epic login and any Cloudflare site off the lists
            out += ["--new"] + [a for a in auto_src if not a.startswith(("--hostlist=", "--hostlist-domains="))]
            out += [f"--hostlist-auto={paths.LISTS / 'list-auto.txt'}", "--hostlist-auto-fail-threshold=3"]
        left = sorted({v for a in out for v in re.findall(r"%[\w~]+%", a)})
        if left:
            raise ValueError(f"{self.name}: unknown variables {left}")
        if self.untrusted:  # чужой пресет: winws работает от админа, файлы только из lists/ и bin/
            check_untrusted(out)
        return out
def parse_bat(path: Path) -> Strategy:
    text = path.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r"\^\s*\r?\n", " ", text)
    m = re.search(r'winws\.exe"\s+(.*)', text)
    if not m:
        raise ValueError(f"no winws command in {path.name}")
    def _split(line: str) -> list[str]:
        """Разбить командную строку .bat с учётом кавычек, но без слэшей-экранов POSIX.

        В .bat кавычки держат пробелы (--name="Domain Quic"), а обратные слэши - обычные символы
        (C:\\Windows\\...): shlex с posix=True съел бы их, а posix=False развалил бы значение с пробелом."""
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
        if t.startswith("--wf-tcp="):
            wf_tcp = t[9:]
        elif t.startswith("--wf-udp="):
            wf_udp = t[9:]
        elif t == "--new":
            profiles.append(Profile(cur))
            cur = []
        else:
            cur.append(t)
    if cur:
        profiles.append(Profile(cur))
    name = re.sub(r"^general\s*\(?|\)?$", "", path.stem) or "default"
    return Strategy(name, wf_tcp, wf_udp, profiles, path)


def import_preset(src: str | Path) -> str:
    """Скопировать чужой general*.bat в data/presets, проверив его тем же разбором. Файл не выполняется.

    Возвращает имя, под которым пресет появится в списке стратегий («свой: …»)."""
    src = Path(src)
    if src.suffix.lower() != ".bat":
        raise ValueError("нужен файл .bat")
    if not src.is_file():
        raise ValueError("файл не найден")
    if src.stat().st_size > PRESET_MAX_BYTES:
        raise ValueError("файл больше 256 КБ, это не похоже на пресет zapret")
    raw = src.read_bytes()  # читаем один раз: проверяем и копируем ровно те байты, что прочитали
    if len(raw) > PRESET_MAX_BYTES:
        raise ValueError("файл больше 256 КБ, это не похоже на пресет zapret")
    if "winws.exe" not in raw.decode("utf-8", errors="replace"):
        raise ValueError("в файле нет команды winws.exe: это не пресет zapret")
    name = re.sub(r"^general\s*\(?|\)?$", "", src.stem).strip() or "preset"
    name = _BAD_NAME.sub("_", name)[:80].strip(" .") or "preset"
    paths.PRESETS.mkdir(parents=True, exist_ok=True)
    dst = paths.PRESETS / f"{name}.bat"
    if dst.exists():  # не затирать чужой пресет молча: пусть пользователь переименует файл
        raise ValueError(f"пресет «{name}» уже есть: переименуйте файл и попробуйте снова")
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.write_bytes(raw)  # проверяем именно те байты, которые попадут в data/presets
    try:
        s = parse_bat(tmp)
        if not s.profiles or not any(a.startswith("--filter-") for pr in s.profiles for a in pr.args):
            raise ValueError("в пресете нет ни одного профиля с --filter-")
        s.untrusted = True  # файл с форума: проверяем аргументы как чужие
        s.argv()  # проверяет %BIN%/%LISTS%, порты, неизвестные переменные и опасные опции winws
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, dst)
    return PRESET_PREFIX + name
_CACHE: tuple[tuple, list[Strategy]] | None = None
def _sources() -> list[tuple[Path, bool]]:
    """(файл, это свой пресет): сначала штатные стратегии, потом пользовательские."""
    vendor = [(p, False) for p in sorted(paths.VENDOR.glob("general*.bat"))]
    presets = [(p, True) for p in sorted(paths.PRESETS.glob("*.bat"))]
    return vendor + presets
def _stamp() -> tuple:
    """Версия содержимого: имена, mtime и размер general*.bat у Flowseal и *.bat в data/presets. Дешевле разбора
    и меняется после добавления своего пресета или правки стратегий.

    Размер нужен потому, что два обновления в одну системную «тик-секунду» могут дать одинаковый mtime.
    stat в try: пресет могли удалить в проводнике между glob и stat, и это не должно ронять окно."""
    files = []
    for p, preset in _sources():
        try:
            st = p.stat()
        except OSError:
            continue
        files.append((str(p), st.st_mtime_ns, st.st_size, preset))
    return (str(paths.VENDOR), str(paths.PRESETS), *files)
def load_all(log=None) -> list[Strategy]:
    """All parseable strategies; a broken .bat (upstream format change or a hand-made preset) is skipped, not fatal.

    Разбор 22 файлов стоит ~37 мс, а вызывается и при старте обхода, и при заполнении списка в окне: держим
    результат до изменения general*.bat или data/presets (кэш сам устаревает по mtime)."""
    global _CACHE
    stamp = _stamp()
    if _CACHE and _CACHE[0] == stamp:
        return list(_CACHE[1])
    out = []
    used: set[str] = set()
    for p, preset in _sources():
        try:
            s = parse_bat(p)
            s.untrusted = preset  # файл из data/presets мог положить кто угодно, проверяем при каждом запуске
            if preset:
                s.name = PRESET_PREFIX + s.name
            if not s.profiles or not any(a.startswith("--filter-") for pr in s.profiles for a in pr.args):
                raise ValueError("no profiles")
            s.argv()  # validates variable substitution
            if s.name in used:  # MY.bat и general (MY).bat: два файла с одним именем не должны сливаться
                n = 2
                while f"{s.name} ({n})" in used:
                    n += 1
                s.name = f"{s.name} ({n})"
            used.add(s.name)
            out.append(s)
        except Exception as e:  # noqa: BLE001
            msg = f"{'пресет' if preset else 'стратегия'} {p.name} пропущен: {e}"
            if log:
                log(msg)
            elif str(p) not in _skipped:  # callers pass no log: a broken file went unnoticed
                _skipped.add(str(p))
                logging.getLogger("zapretauto").warning(msg)
    if not out and not _skipped_all:
        _skipped_all.append(1)
        logging.getLogger("zapretauto").error("ни одна стратегия zapret не распознана, формат general*.bat изменился?")
    _CACHE = (stamp, out)
    return list(out)
_skipped: set[str] = set()
_skipped_all: list[int] = []
def mix(name: str, picks: dict[str, Strategy], base: Strategy) -> Strategy:
    """Build a strategy from `base`, replacing each group's profile with the one from picks[group]."""
    profiles = []
    for p in base.profiles:
        src = picks.get(p.group)
        alt = next((q for q in src.profiles if q.group == p.group), None) if src else None
        profiles.append(alt or p)
    untrusted = base.untrusted or any(s.untrusted for s in picks.values())
    return Strategy(name, base.wf_tcp, base.wf_udp, profiles, untrusted=untrusted)


def to_bat(s: Strategy) -> str:
    """Собрать general*.bat из стратегии: ручной микс сохраняется пресетом, его можно открыть и поправить."""
    parts = [f"--wf-tcp={s.wf_tcp}", f"--wf-udp={s.wf_udp}"]
    for i, p in enumerate(s.profiles):
        if i:
            parts.append("--new")
        # значение с пробелом (--name="Domain Quic") при обратном разборе должно остаться одним аргументом
        parts.extend(f'"{a}"' if any(c.isspace() for c in a) else a for a in p.args)
    return ("@echo off\r\nchcp 65001 > nul\r\n:: собран в ZapretAuto (ручной микс)\r\n"
            f'"%BIN%winws.exe" {" ".join(parts)}\r\n')


def save_preset(name: str, s: Strategy) -> str:
    """Сохранить стратегию в data/presets (ручной микс) и вернуть имя для списка стратегий.

    Пишем во временный файл и подменяем только после успешного разбора: старый пресет с тем же именем
    не должен пропасть, если новый почему-то не читается."""
    clean = _BAD_NAME.sub("_", name)[:80].strip(" .") or "mix"
    paths.PRESETS.mkdir(parents=True, exist_ok=True)
    dst = preset_path(name)
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.write_text(to_bat(s), encoding="utf-8")
    try:
        check = parse_bat(tmp)  # файл должен читаться обратно, иначе winws не запустится
        check.untrusted = True  # он ляжет в data/presets: проверяем как чужой, а не как штатный
        check.argv()
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, dst)
    return PRESET_PREFIX + clean


def preset_path(name: str) -> Path:
    """Файл, в который save_preset запишет это имя (для проверки «уже есть» до записи)."""
    clean = _BAD_NAME.sub("_", name)[:80].strip(" .") or "mix"
    return paths.PRESETS / f"{clean}.bat"


def user_presets() -> list[Strategy]:
    """Только свои пресеты: по ним страница «Микс» показывает список с удалением."""
    return [s for s in load_all() if s.path is not None and s.path.parent == paths.PRESETS]


def delete_preset(name: str) -> bool:
    """Удалить свой пресет по имени из списка («свой: …»). Штатные стратегии не трогаются."""
    s = next((x for x in load_all() if x.name == name), None)
    if s is None or s.path is None or s.path.parent != paths.PRESETS:
        return False
    try:
        s.path.unlink()
    except OSError:
        return False
    return True
