"""Страница игр: слежение, список, исключения, общая база адресов."""
import re
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
)

from app.gui.shared import gamewatch, strategies

from .window_base import WindowBase

if TYPE_CHECKING:
    pass

class GamesMixin(WindowBase):
    def start_watcher(self):
        if not gamewatch or self.watcher:
            return
        self.watcher = gamewatch.GameWatcher(lambda *a: self.bridge.games_changed.emit(), self.bridge.log.emit)
        self.watcher.start()
        self.log("слежение за играми включено")
        self.fill_games()  # known games show at once: the table used to fill only when a game got new IPs

    def stop_watcher(self):
        if self.watcher:
            self.watcher.stop()
            self.watcher = None
            self.log("слежение за играми выключено")
            self.fill_games()

    def _game_flags(self) -> tuple[bool, bool]:
        if not self.settings.get("game_capture", True):
            return (False, False)  # games are left alone: no game ports in the capture filter
        # пока человек не трогал галочки, найденная игра включает фильтр сразу (как до 2.5.1); явное
        # «выключено» остаётся выключенным (issue #17)
        wanted = self._game_udp_wanted()
        tcp = self.settings["game_tcp"] if "game_tcp" in self.settings else wanted
        udp = self.settings["game_udp"] if "game_udp" in self.settings else wanted
        return bool(tcp), bool(udp)

    def _auto_enable_game_filter(self):
        """Первая найденная игра сама включает игровой фильтр и запоминает это: выключенное человеком
        остаётся выключенным, а не включается обратно на каждом запуске игры."""
        if not self.settings.get("game_capture", True) or not self._game_udp_wanted():
            return
        keys = [k for k in ("game_tcp", "game_udp") if k not in self.settings]
        if not keys:
            return
        self.save(**{k: True for k in keys})
        for k in keys:
            cb = self.cb.get(k)
            if cb is not None:
                cb.blockSignals(True)
                cb.setChecked(True)
                cb.blockSignals(False)

    def _apply_game_flags(self):
        """Restart winws to switch the game filter on, but not while a game is logging in."""
        if not self.runner.running or self.busy or self._game_flags() == getattr(self, "_run_flags", None):
            return
        from app.gamewatch import LOGIN_GRACE
        games = self.watcher.games() if self.watcher else {}
        wait = max([LOGIN_GRACE - (time.time() - g.get("started", 0)) for g in games.values() if g.get("active")]
                   or [0])
        if wait > 0:
            QTimer.singleShot(int(wait * 1000) + 500, self._apply_game_flags)
            return
        self.start_runner()

    def on_games_changed(self):
        self._auto_enable_game_filter()
        self.fill_games()
        if self.runner.running and not self.busy:
            # winws re-reads the changed ipset-games.txt by itself; restart only when the game filter ports
            # have to be switched on (first game), restarts would drop live match connections
            if self._game_flags() != getattr(self, "_run_flags", None):
                self._apply_game_flags()
            games = self.watcher.games() if self.watcher else {}
            known = set(self.settings.get("games_notified", []))
            new = [exe for exe, g in games.items() if g.get("ips") and exe not in known]
            if new:  # tell once per game; later additions are routine and silent
                self.save(games_notified=sorted(known | set(new)))
                names = ", ".join(n.rsplit(".", 1)[0] for n in new)
                msg = f"Найдена игра: {names}. Обход для её серверов включён."
                self.notify(msg)
            else:
                if time.time() - getattr(self, "_games_logged", 0) < 60:
                    return  # the list is written within a second of each new server: one line a minute is enough
                msg = "обновлены адреса игровых серверов"
            self._games_logged = time.time()
            self.log(msg)

    def _selected_exes(self) -> list[str]:
        """Все процессы выбранной строки: одну игру могут вести лаунчер и клиент с разными exe."""
        r = self.table.currentRow()
        item = self.table.item(r, 0) if r >= 0 else None
        if item is None:
            return []
        exes = item.data(Qt.ItemDataRole.UserRole + 1)
        if exes:
            return list(exes)
        one = item.data(Qt.ItemDataRole.UserRole)
        return [one] if one else []

    def show_games_menu(self, pos):
        """Правая кнопка по строке: «Обход», «Сбросить адреса», «Не игра»."""
        row = self.table.indexAt(pos).row()
        if row < 0:
            return
        self.table.selectRow(row)
        exes = self._selected_exes()
        if not exes:
            return
        excl = {x.lower() for x in self.settings.get("games_exclude", [])}
        menu = QMenu(self)
        act = menu.addAction("Обход для этой игры")
        act.setCheckable(True)
        act.setChecked(not all(e in excl for e in exes))
        act.triggered.connect(lambda on: self._set_excluded_many(exes, on))
        menu.addSeparator()
        menu.addAction("Профиль игры…", self.edit_game_profile)
        menu.addAction("Сбросить адреса", self.reset_game)
        menu.addAction("Не игра", self.ignore_game)
        try:
            menu.exec(self.table.viewport().mapToGlobal(pos))
        finally:
            menu.deleteLater()  # a context menu per right-click otherwise stayed until the window closed

    def ignore_game(self):
        exes = self._selected_exes()
        if not exes:
            QMessageBox.information(self, "ZapretAuto", "Сначала выберите игру в списке.")
            return
        for exe in exes:
            self.set_game_ignored(exe, True)

    def edit_game_profile(self):
        """Профиль одной игры: свои порты, домены серверов и обход её сайтов."""
        exes = self._selected_exes()
        if not exes:
            QMessageBox.information(self, "Профиль игры", "Сначала выберите игру в списке.")
            return
        if not gamewatch:
            return
        profiles = self.settings.get("games_profiles") or {}
        cur = profiles.get(exes[0].lower()) or {}
        default_tcp, default_udp = strategies.game_ports()
        dlg = QDialog(self)
        dlg.setWindowTitle("Профиль игры")
        form = QFormLayout(dlg)
        tcp = QLineEdit(cur.get("ports_tcp") or "")
        tcp.setPlaceholderText(f"по умолчанию: {default_tcp}")
        tcp.setToolTip("Порты TCP этой игры через запятую и дефис. Пусто — общий список из настроек.")
        udp = QLineEdit(cur.get("ports_udp") or "")
        udp.setPlaceholderText(f"по умолчанию: {default_udp}")
        udp.setToolTip("Порты UDP этой игры. Пусто — общий список из настроек.")
        domains = QPlainTextEdit("\n".join(cur.get("domains") or []))
        domains.setMaximumHeight(90)
        domains.setPlaceholderText("свои домены серверов игры, по одному в строке")
        web = QComboBox()
        for label, value in (("Как в общих настройках", None), ("Обходить сайты игры", True),
                             ("Не трогать сайты игры", False)):
            web.addItem(label, value)
        for i in range(web.count()):
            if web.itemData(i) == cur.get("web_bypass"):
                web.setCurrentIndex(i)
                break
        form.addRow(QLabel(f"Игра: {', '.join(exes)}"))
        form.addRow("Порты TCP", tcp)
        form.addRow("Порты UDP", udp)
        form.addRow("Домены серверов", domains)
        form.addRow("Сайты и вход", web)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        data = {"ports_tcp": tcp.text(), "ports_udp": udp.text(),
                "domains": [d for d in (x.strip() for x in domains.toPlainText().splitlines()) if d],
                "web_bypass": web.currentData()}
        try:
            self.save_game_profile(exes, data)
        except ValueError as e:
            QMessageBox.warning(self, "Профиль игры", str(e))

    def save_game_profile(self, exes: list[str], data: dict):
        """Проверить и сохранить профиль (его же использует диалог; вынесено для тестов)."""
        tcp = str(data.get("ports_tcp") or "").replace(" ", "")
        udp = str(data.get("ports_udp") or "").replace(" ", "")
        if tcp and not strategies.valid_ports(tcp):
            raise ValueError("Порты TCP записаны неверно: нужны числа 1–65535 через запятую или дефис.")
        if udp and not strategies.valid_ports(udp):
            raise ValueError("Порты UDP записаны неверно: нужны числа 1–65535 через запятую или дефис.")
        domains = []
        for d in data.get("domains") or []:
            d = str(d).strip().lower()
            if d and not re.fullmatch(r"(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}", d):
                raise ValueError(f"Домен «{d[:60]}» записан неверно.")
            if d:
                domains.append(d)
        clean = gamewatch.clean_profiles({exes[0]: {"ports_tcp": tcp, "ports_udp": udp, "domains": domains,
                                                    "web_bypass": data.get("web_bypass")}})
        entry = clean.get(exes[0].lower())
        profiles = dict(self.settings.get("games_profiles") or {})
        for exe in exes:
            if entry:
                profiles[exe.lower()] = dict(entry)
            else:
                profiles.pop(exe.lower(), None)
        self.save(games_profiles=profiles)
        if self.watcher:
            self.watcher.set_profiles(profiles)
        self.log("профиль игры " + ", ".join(exes) + (" сохранён" if entry else " очищен"))
        self.fill_games()

    def set_game_ignored(self, exe: str, on: bool):
        ign = set(self.settings.get("games_ignore", []))
        excl = {x.lower() for x in self.settings.get("games_exclude", [])}
        nocap = dict(self.settings.get("nocapture", {}))  # exe -> its servers, kept out of winws entirely
        if on:
            g = (self.watcher.games().get(exe) if self.watcher else None) or self.settings.get("games", {}).get(exe)
            if g and g.get("ips"):
                nocap[exe] = sorted(g["ips"])
        else:
            nocap.pop(exe, None)
        self.save(games_ignore=sorted(ign | {exe} if on else ign - {exe}), nocapture=nocap,
                  games_exclude=sorted(excl - {exe}))  # an ignored program is not a game: no exclusion needed
        if self.runner.running and not self.busy:
            self.start_runner()  # the capture filter changes only on restart
        if on and self.watcher:  # not a game: its servers must leave the game ipset (and the game filter)
            self.watcher.set_excluded(exe, False)
            self.watcher.reset_game(exe)
        self.log(f"{exe}: обход для игры " + ("выключен" if on else "снова включён"))
        self.fill_games()

    def _set_excluded_many(self, exes: list[str], in_bypass: bool):
        """Переключить «Обход» сразу для всех процессов строки: один fill_games и один перезапуск в конце."""
        for i, exe in enumerate(exes):
            last = i == len(exes) - 1
            self.set_game_excluded(exe, not in_bypass, refresh=last, restart=last)

    def _row_exes(self, row: int) -> list[str]:
        item = self.table.item(row, 0)
        if item is None:
            return []
        exes = item.data(Qt.ItemDataRole.UserRole + 1)
        if exes:
            return list(exes)
        one = item.data(Qt.ItemDataRole.UserRole)
        return [one] if one else []

    def _on_game_check(self, item):
        """«Обход» column: a checked box keeps the game's servers in the bypass."""
        if item.column() != 4:
            return
        self._set_excluded_many(self._row_exes(item.row()), item.checkState() == Qt.CheckState.Checked)

    def set_game_excluded(self, exe: str, on: bool, refresh: bool = True, restart: bool = True):
        """Keep one game out of the bypass without removing it from the list (the «Обход» checkbox)."""
        if not self.settings.get("game_capture", True) and on:
            return  # the global switch is off: nothing to bring back per game
        excl = {x.lower() for x in self.settings.get("games_exclude", [])}
        nocap = dict(self.settings.get("nocapture", {}))
        if on:
            g = (self.watcher.games().get(exe) if self.watcher else None) or self.settings.get("games", {}).get(exe)
            if g and g.get("ips"):
                nocap[exe] = sorted(g["ips"])
        else:
            nocap.pop(exe, None)
        self.save(games_exclude=sorted(excl | {exe} if on else excl - {exe}), nocapture=nocap)
        if self.watcher:
            self.watcher.set_excluded(exe, on)  # ipset-exclude-games: winws re-reads it live
        if restart and self.runner.running and not self.busy:
            self.start_runner()  # the capture filter changes only on restart
        self.log(f"{exe}: " + ("вне обхода, его серверы обход не трогает" if on else "снова в обходе"))
        if refresh:
            self.fill_games()

    def reset_game(self):
        exes = self._selected_exes()
        if not exes or not self.watcher:
            return
        for exe in exes:
            self.watcher.reset_game(exe)
            self.log(f"IP игры сброшены: {exe}")
        self.fill_games()

    def exclude_app(self):
        """A program broken by the bypass: its web servers (80/443) leave the IP-list profiles, as launchers'.
        The watcher learns them from its traffic, so watching turns on."""
        path, _ = QFileDialog.getOpenFileName(self, "Какая программа не работает с обходом?", "", "Программы (*.exe)")
        if not path:
            return
        exe = path.replace("/", "\\").rsplit("\\", 1)[-1].lower()
        self.save(apps_exclude=sorted(set(self.settings.get("apps_exclude", [])) | {exe}), game_watch=True)
        self._ensure_watcher()
        self.log(f"обход не будет трогать серверы {exe}")
        QMessageBox.information(self, "ZapretAuto", f"Готово: обход перестанет трогать серверы {exe}.\n\n"
                                "Перезапустите программу, её адреса соберутся сами за пару секунд, и она "
                                "должна заработать. Отменить: «Списки» → «Программы, которые обход не трогает».")

    def _ensure_watcher(self):
        if not self.watcher:
            self.cb["game_watch"].blockSignals(True)
            self.cb["game_watch"].setChecked(True)
            self.cb["game_watch"].blockSignals(False)
            self.start_watcher()

    def add_game(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите exe игры", "", "Программы (*.exe)")
        if path:
            exe = path.replace("/", "\\")
            name = exe.rsplit("\\", 1)[-1].lower()
            ignored = name in {x.lower() for x in self.settings.get("games_ignore", [])}
            if self.watcher and name in self.watcher.games() and not ignored:
                found = None
                for i in range(self.table.rowCount()):
                    it = self.table.item(i, 0)
                    if it is None:
                        continue
                    exes = it.data(Qt.ItemDataRole.UserRole + 1) or [it.data(Qt.ItemDataRole.UserRole)]
                    if name in exes:
                        found = i
                        break
                if found is not None:
                    self.table.selectRow(found)
                QMessageBox.information(self, "ZapretAuto", f"{name} уже есть в списке игр.")
                return
            self.save(games_force=sorted(set(self.settings.get("games_force", [])) | {exe}),
                      games_ignore=[x for x in self.settings.get("games_ignore", []) if x.lower() != name],
                      games_exclude=[x for x in self.settings.get("games_exclude", []) if x.lower() != name],
                      game_watch=True)  # adding a game by hand means "watch it": also undo «Не игра»/«вне обхода»
            self._ensure_watcher()
            if self.watcher:
                self.watcher.set_excluded(name, False)
                self.watcher.add_manual(exe)
            self.log(f"игра добавлена: {exe}")
            self.fill_games()

    def share_games(self):
        games = self.watcher.games() if self.watcher else {}
        ign = set(self.settings.get("games_ignore", []))
        found = {exe: sorted(g["ips"]) for exe, g in games.items() if g.get("ips") and exe not in ign}
        if not found:
            QMessageBox.information(self, "ZapretAuto", "Пока нечем делиться: адреса появятся, когда вы поиграете.")
            return
        text = ("Отправить адреса серверов игр в общую базу?\n\n" + ", ".join(sorted(found)) + "\n\n"
                "У других пользователей эти игры заработают с первого запуска. Отправляются только адреса "
                "серверов игр, без вашего IP. Откроется страница GitHub (нужен аккаунт), там нажмите «Create».")
        if QMessageBox.question(self, "Поделиться адресами игр", text) != QMessageBox.StandardButton.Yes:
            return
        import webbrowser

        from app import __version__, sharedb
        webbrowser.open(sharedb.games_report_url(__version__, found,
                                                 self.watcher.web_nets() if self.watcher else []))
        self.log("открыта страница отправки адресов игр")
