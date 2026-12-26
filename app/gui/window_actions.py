"""Действия окна: обход, диагностика, подбор стратегии, отчёты."""
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app import engine as enginemod
from app import engine2, paths
from app.gui.shared import (
    AUTO,
    ROOT,
    TASK,
    UPDATE_EVERY,
    Worker,
    backup,
    diag,
    dns,
    lists,
    logs,
    q,
    stats,
    strategies,
    tester,
    updater,
    whitelist,
)
from app.gui.sitecheck import _site_check, _with_direct_path

from .window_base import WindowBase

if TYPE_CHECKING:
    pass

ROLLBACK_MIN_DELAY = 300  # через сколько минут после удачного подбора проверяем новую стратегию

class ActionsMixin(WindowBase):
    def _locked_for_actions(self) -> bool:
        """Идёт операция, которая не должна пересекаться с переключением/подбором/DNS/обновлением."""
        return bool(self.busy or self._diag_running or self._fix_busy or self._dns_busy
                    or getattr(self, "_app_updating", False))

    def notify(self, text: str):
        """Уведомление в трее; отключается галочкой «Уведомления»."""
        if self.settings.get("notifications", True):
            self.tray.showMessage("ZapretAuto", text)

    def run_diag(self):
        """Сначала обычные проверки, потом белые списки: их видно только без обхода, его выключаем на 5-10 с."""
        if self._locked_for_actions() or getattr(self, "_check_running", False):
            return  # второе нажатие «Найти проблемы» только смешало бы два прогона
        self._diag_running = True
        self.btn_diag.setText("Проверка...")
        self._sync_diag_controls()
        def first(rows):
            self._diag_rows = rows or []
            was = self.runner.running
            if was:
                self._expect_running = False
                self.runner.stop()
            def second(rep):
                if was:
                    self.start_runner()
                self.on_diag_done(list(self._diag_rows) + [whitelist.diag_item(rep)])
            def check(log):
                try:
                    return whitelist.check()
                except Exception as e:  # noqa: BLE001 (не даём одной проверке уронить диагностику)
                    log(f"белые списки: не удалось проверить ({e})")
                    return {"verdict": "unknown"}
            self._run(check, second)
        self._run(lambda log: diag.run_checks(), first)

    def on_diag_done(self, res):
        self._diag_running = False
        self._last_diag = res
        self.btn_diag.setText("Найти проблемы")
        self._render_diag()  # после прогона пояснение больше не нужно
        self._sync_diag_controls()

    def _fixable(self) -> list[str]:
        """Исправления для «Исправить все»: только найденные проблемы, без «Убрать» (это удаление, а не починка)."""
        out: list[str] = []
        for r in getattr(self, "_last_diag", None) or []:
            fix = r.get("fix")
            if fix and r.get("level") in ("err", "warn") and r.get("fix_label") != "Убрать" and fix not in out:
                out.append(fix)
        return out

    def _render_diag(self):
        """Таблица по последнему прогону: кнопки исправлений, а у идущей строки «Исправляю…» и полоска."""
        t = self.diag_table
        t.setRowCount(0)
        self._fix_buttons = {}
        self._fix_cells = {}
        from app.gui.style import C
        col = {"ok": C["good"], "warn": C["warn"], "err": C["error"]}
        order = {"err": 0, "warn": 1}
        for r in sorted(getattr(self, "_last_diag", None) or [], key=lambda r: order.get(r["level"], 2)):
            i = t.rowCount()  # problems first
            t.insertRow(i)
            a = QTableWidgetItem(("●  " if r["level"] != "ok" else "") + r["label"])
            a.setForeground(QColor(col.get(r["level"], C["outline"])))
            t.setItem(i, 0, a)
            detail = r["detail"] or ""
            cell = QTableWidgetItem(detail if len(detail) <= 180 else detail[:177].rstrip() + "…")
            cell.setToolTip(detail)  # полный текст: в таблице он бы растянул строку на три
            t.setItem(i, 1, cell)
            if r.get("fix"):
                t.setCellWidget(i, 2, self._fix_cell(r["fix"], r))
        t.resizeRowsToContents()
        self.diag_hint.setVisible(not t.rowCount())

    def _fix_cell(self, fix: str, r: dict) -> QWidget:
        """Кнопка исправления и её загрузка: «Исправляю…» жёлтым и тонкая полоска, вместо второй кнопки."""
        cell = QWidget()  # centered, natural height: a bare cell widget stretched over a tall row
        lay = QVBoxLayout(cell)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(2)
        b = q(QPushButton(r.get("fix_label") or "Исправить"), objectName="tonal" if r["level"] != "ok" else "text")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda _=False, f=fix: self.apply_fix(f))
        busy = QWidget()
        bl = QVBoxLayout(busy)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(2)
        bl.addWidget(q(QLabel("Исправляю…"), objectName="warn"))
        bar = q(QProgressBar(), objectName="thin")
        bar.setRange(0, 0)  # indeterminate: the fix has no total to show
        bar.setTextVisible(False)
        bl.addWidget(bar)
        busy.hide()  # hidden until this row's fix runs: no empty space in the cell
        lay.addWidget(b)
        lay.addWidget(busy)
        self._fix_buttons[fix] = b
        self._fix_cells[fix] = (b, busy)
        return cell

    def _sync_diag_controls(self):
        """Кнопки диагностики: во время прогона проверок, исправления или подбора нажимать нечего."""
        locked = self._diag_running or self._fix_busy or bool(self.busy)
        for b in getattr(self, "_fix_buttons", {}).values():
            b.setEnabled(not locked)
        self.btn_diag.setEnabled(not locked)
        self.btn_fix_all.setEnabled(not locked and bool(self._fixable()))
        self.btn_fix_all.setText("Исправляю…" if self._fix_busy and self._fix_summary else "Исправить все")

    def apply_fix(self, fix):
        """Одно исправление; пока оно идёт, ни его, ни соседние кнопки нажать нельзя."""
        if self._fix_busy or self._diag_running or self.busy:
            return  # двойное нажатие не запускает исправление дважды
        self._start_fixes([fix])

    def fix_all(self):
        """По очереди выполнить все найденные исправления и проверить обход один раз в конце."""
        if self._fix_busy or self._diag_running or self.busy:
            return
        fixes = self._fixable()
        if fixes:
            self._start_fixes(fixes)

    def _start_fixes(self, fixes: list[str]):
        self._fix_labels = {r["fix"]: r["label"] for r in getattr(self, "_last_diag", None) or [] if r.get("fix")}
        self._fix_queue = list(fixes)
        self._fix_results = []
        self._fix_summary = len(fixes) > 1
        self._fix_busy = True
        self._next_fix()

    def _next_fix(self):
        if not self._fix_queue:  # всё сделано: сводка и повторная проверка
            self._finish_fixes()
            return
        fix = self._fix_queue.pop(0)
        self._fix_active = fix
        for b, busy in self._fix_cells.values():  # прошлая строка возвращает кнопку
            b.show()
            busy.hide()
        pair = self._fix_cells.get(fix)
        if pair:  # эта строка показывает загрузку вместо кнопки
            b, busy = pair
            b.hide()
            busy.show()
            self.diag_table.resizeRowsToContents()
        self._sync_diag_controls()
        self._run(lambda log: diag.apply_fix(fix), lambda msg: self._fix_done(fix, msg))

    def _fix_done(self, fix, msg):
        msg = msg or "не удалось, подробности в журнале"
        self.log(f"исправление {fix}: {msg}")
        self._fix_results.append((self._fix_labels.get(fix, fix), msg))
        self._next_fix()

    def _finish_fixes(self):
        results, summary = self._fix_results, self._fix_summary
        self._fix_busy, self._fix_active = False, None
        self._fix_queue, self._fix_results, self._fix_summary = [], [], False
        self._render_diag()  # кнопки на место: сводка показывается уже поверх обычной таблицы
        self._sync_diag_controls()
        if results:
            text = "\n".join(f"{label}: {msg}" for label, msg in results) if summary else results[0][1]
            QMessageBox.information(self, "Диагностика", text)
        self.run_diag()  # после исправлений обход проверяется заново

    def _update_list_count(self):
        n = sum(1 for ln in self.list_edit.toPlainText().splitlines()
                if ln.strip() and not ln.strip().startswith("#"))
        self.lbl_list_count.setText(f"Записей: {n}")

    def load_list(self, *_):
        key = self.list_combo.currentData()
        old_key = getattr(self, "_list_key", None)
        if (old_key is not None and key != old_key
                and self.list_edit.toPlainText() != getattr(self, "_list_loaded", "")):
            if QMessageBox.question(
                    self, "Списки", "В списке есть несохранённые изменения. Переключиться без сохранения?") \
                    != QMessageBox.StandardButton.Yes:
                i = self.list_combo.findData(old_key)
                if i >= 0:
                    self.list_combo.blockSignals(True)
                    self.list_combo.setCurrentIndex(i)
                    self.list_combo.blockSignals(False)
                return
        if key == "apps_exclude":
            text = "".join(x + "\n" for x in self.settings.get("apps_exclude", []))
            self.list_edit.setPlainText(text)
            self._list_key, self._list_loaded = key, text
            self._update_list_count()
            return
        p = lists.user_list_paths()[key]
        try:
            text = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""  # на чистой установке файла ещё нет: это норма, не пугаем пользователя
        except (OSError, UnicodeDecodeError):
            self.log(f"список {p.name} не прочитан: файл занят или в другой кодировке")
            text = ""
        self.list_edit.setPlainText(text)
        self._list_key, self._list_loaded = key, text
        self._update_list_count()

    def save_list(self):
        if self.list_combo.currentData() == "apps_exclude":
            apps = sorted({ln.strip().lower() for ln in self.list_edit.toPlainText().splitlines()
                           if ln.strip().lower().endswith(".exe")})
            self.save(apps_exclude=apps)
            self._list_key = "apps_exclude"
            self._list_loaded = self.list_edit.toPlainText()
            self._update_list_count()
            self.log("сохранён список программ, которые обход не трогает")
            return
        p = lists.user_list_paths()[self.list_combo.currentData()]
        p.parent.mkdir(parents=True, exist_ok=True)
        text = self.list_edit.toPlainText()
        if not any(ln.strip() and not ln.strip().startswith("#") for ln in text.splitlines()):
            # winws refuses empty lists (and re-reads them live): keep a harmless placeholder entry
            text = text.rstrip() + ("\n" if text.strip() else "") + (
                "203.0.113.113/32" if p.name.startswith("ipset") else "domain.example.abc") + "\n"
            self.list_edit.setPlainText(text)
        from app import paths
        try:
            paths.write_list(p, text)
        except OSError as e:
            self.log(f"список {p.name} не сохранён: {e}")
            QMessageBox.warning(self, "Списки", f"Не удалось сохранить {p.name}:\n{e}\n\n"
                                "Текст остался в редакторе — исправьте причину и сохраните снова.")
            return
        self._update_list_count()
        self._list_key = self.list_combo.currentData()
        self._list_loaded = self.list_edit.toPlainText()
        self.log(f"сохранён {p.name}")

    # ---------- engine selection ----------
    def on_engine_choice(self, _i: int = 0):
        """Подсказка под списком относится к выбранному движку, а не к активному: иначе «Версия 1.10.4»
        рядом с выбранным 2.0.0 выглядела как уже включённый 2.0.0."""
        if not hasattr(self, "engine_combo"):
            return
        self.btn_engine.setText("Переключить")
        chosen = enginemod.normalize(self.engine_combo.currentData())
        if chosen == enginemod.FLOWSEAL2 and not engine2.installed():
            self.lbl_engine.setText("Flowseal 2.0.0 не установлен в этой сборке")
        elif chosen != self.engine:
            self.lbl_engine.setText(f"Будет включён: {enginemod.title(chosen)}")
        else:
            self.lbl_engine.setText(f"Версия {enginemod.version(self.engine)}")

    def _engine_action(self):
        if not hasattr(self, "engine_combo"):
            return
        self.switch_engine(self.engine_combo.currentData())

    def _sync_engine_ui(self):
        """Вернуть карточку движка к реальному состоянию: combo = активный движок, подпись = его версия.

        Вызывается только при постройке окна, старте и фактическом переключении. refresh() каждые 2 с
        этого не делает: иначе выбранный в списке 2.0.0 сбрасывался до нажатия «Переключить»."""
        if not hasattr(self, "engine_combo"):
            return
        i = self.engine_combo.findData(self.engine)
        self.engine_combo.blockSignals(True)
        self.engine_combo.setCurrentIndex(max(i, 0))
        self.engine_combo.blockSignals(False)
        self.on_engine_choice()
        self._update_version_label()
        if hasattr(self, "page_mix"):
            # Ручной микс собирает пресеты 1.x: для 2.0.0 он несовместим и недоступен с пояснением.
            manual = self.engine != enginemod.FLOWSEAL2
            self.tabs.setTabVisible(self.tabs.indexOf(self.page_mix), manual)
        if hasattr(self, "btn_mix"):
            manual = self.engine != enginemod.FLOWSEAL2
            self.btn_mix.setEnabled(manual and not self.busy)  # 2.0.0: недоступна, текст и подсказка объясняют
            self.btn_mix.setText("Собрать микс вручную…" if manual else "Микс вручную (только 1.10.4)")
            self.btn_mix.setToolTip(
                "Взять Discord из одной стратегии, YouTube из другой, игры из третьей. Откроется страница "
                "«Микс», результат сохранится пресетом «свой: …»." if manual else
                "Ручной микс доступен только для Flowseal 1.10.4: пресеты 1.x несовместимы с 2.0.0. "
                "Для 2.0.0 микс собирается автоматически во время подбора.")

    def switch_engine(self, engine: str):
        """Переключить движок: остановить старый, сохранить его стратегию, запустить новый."""
        engine = enginemod.normalize(engine)
        if engine == self.engine:
            self._sync_engine_ui()
            return
        if self._locked_for_actions() or getattr(self, "_check_running", False):
            self._sync_engine_ui()
            return
        if engine == enginemod.FLOWSEAL2 and not engine2.installed():
            self.log("Flowseal 2.0.0 не установлен в этой сборке")
            self._sync_engine_ui()
            return
        if self.runner.running or self._expect_running:
            if QMessageBox.question(self, "Движок", f"Переключить на {enginemod.title(engine)}?\n\n"
                                   "Обход перезапустится, соединения на несколько секунд прервутся.") \
                    != QMessageBox.StandardButton.Yes:
                self._sync_engine_ui()
                return
            # The modal dialog runs a nested event loop: a timer could start a pick, diagnostics or a fix
            # while it was open. Finishing the switch now would run that job under another engine and save
            # its result to the wrong engine's strategy. Re-check the guard after the dialog.
            if self.busy or self._diag_running or self._fix_busy:
                self.log("переключение движка отложено: идёт подбор или диагностика")
                self._sync_engine_ui()
                return
            if engine == self.engine:
                self._sync_engine_ui()
                return
        old = self.engine
        old_choice = self.settings.get("strategy") or {}
        old_auto = self._auto_choice()  # «Авто» старого движка: sync before the switch drops the active copy
        new_choice = self.settings.get(enginemod.STRATEGY_KEYS[engine]) or {}
        was = self.runner.running or self._expect_running
        self._expect_running = False
        self._health_fails = 0  # судим о новом движке по новым проверкам, а не по сбоям старого
        self.runner.stop()
        kw: dict = {enginemod.STRATEGY_KEYS[old]: old_choice, "strategy": new_choice}
        if old_auto:
            kw[self._auto_key(old)] = old_auto
        self.save(engine=engine, engine_choice_made=True, rollback={}, **kw)
        self.settings = tester.load_settings()
        self.engine = engine
        self.runner = enginemod.runner(engine)
        self.reload_strategies()
        self._sync_engine_ui()
        self.log(f"движок: {enginemod.title(engine)} {enginemod.version(engine)}")
        if was or new_choice:
            self.start_runner()
        self.refresh()

    def start_runner(self):
        if self._locked_for_actions() or getattr(self, "_check_running", False):
            return False
        self._check_note = ""  # старый результат ручной проверки не должен висеть после нового запуска
        s = tester.chosen_strategy(self.engine)
        if not s:
            self.error = "Стратегия не выбрана, нажмите «Подобрать заново»."
            self.refresh()
            return False
        try:
            flags = self._game_flags()
            skip = {ip for ips in self.settings.get("nocapture", {}).values() for ip in ips}
            self.runner.start(s, *flags, self.settings.get("auto_hostlist", True), skip)
            self._run_flags = flags
            self.log(f"запущено: {s.name}")
            stats.record("start")
            self.error = ""
            self._expect_running = True
            self._health_fails = 0  # прежние сбои относились к другому запуску/движку
        except Exception as e:  # noqa: BLE001
            self.log(f"ошибка запуска: {e}")
            self.error = "Не удалось запустить обход. Откройте раздел «Диагностика» → «Найти проблемы»."
            self._explain_failure()
        self.refresh()
        return self.runner.running

    def send_report(self, what: str | None = None):
        """Publish the problem as a GitHub issue (the user confirms it on the page)."""
        if what is None:
            what, ok = QInputDialog.getText(self, "Отправить отчёт",
                                            "Коротко: что не работает? (например: Discord не грузится)")
            if not ok:
                return
        import webbrowser
        url = logs.issue_url(what, getattr(self, "_last_diag", None))
        webbrowser.open(url)
        self.log("открыта страница отправки отчёта на GitHub")

    def save_report(self):
        default = str(Path.home() / "Desktop" / f"ZapretAuto-report-{time.strftime('%Y%m%d-%H%M')}.zip")
        if QMessageBox.question(
                self, "Отчёт",
                "В архив попадут журнал, диагностика, настройки и ваши адреса проверок. "
                "Не отправляйте его посторонним. Сохранить отчёт?") != QMessageBox.StandardButton.Yes:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить отчёт", default, "Zip (*.zip)")
        if not path:
            return
        diag_rows = getattr(self, "_last_diag", None)
        def done(p):
            if p:
                self.log(f"отчёт сохранён: {p}")
                QMessageBox.information(self, "ZapretAuto", f"Отчёт сохранён:\n{p}\n\nОтправьте этот файл "
                                                           "разработчику. В архиве есть настройки, в том числе "
                                                           "ваши адреса проверок.")
        def work(log):
            rows = diag_rows
            if rows is None:  # diagnostics not run yet: the report is much less useful without them
                log("отчёт: запускаю диагностику…")
                rows = diag.run_checks()
            return logs.make_report(Path(path), rows)
        self._run(work, done)

    def export_backup(self):
        """Сохранить settings.json и свои пресеты в zip: пригодится при переустановке/переносе."""
        default = str(Path.home() / "Desktop" / f"ZapretAuto-backup-{time.strftime('%Y%m%d-%H%M')}.zip")
        path, _ = QFileDialog.getSaveFileName(self, "Экспортировать настройки и пресеты", default, "Zip (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            info = backup.export_backup(path)
        except OSError as e:
            self.log(f"экспорт настроек: ошибка {e}")
            QMessageBox.warning(self, "Экспорт", f"Не удалось сохранить резервную копию:\n{e}")
            return
        self.log(f"резервная копия сохранена: {path} (пресетов: {info['presets']})")
        QMessageBox.information(self, "Экспорт", f"Сохранено:\n{path}\n\nПресетов: {info['presets']}.")

    def import_backup(self):
        """Восстановить настройки и пресеты из zip. Применяется после перезапуска программы."""
        path, _ = QFileDialog.getOpenFileName(self, "Импортировать настройки и пресеты", "",
                                              "Zip (*.zip)")
        if not path:
            return
        if QMessageBox.question(self, "Импорт", "Заменить текущие настройки и пресеты настройками из архива?\n\n"
                                "Текущие settings.json и пресеты с теми же именами сохранятся в data/import-backup.") \
                != QMessageBox.StandardButton.Yes:
            return
        try:
            info = backup.import_backup(path)
        except (OSError, ValueError) as e:
            self.log(f"импорт настроек: ошибка {e}")
            QMessageBox.warning(self, "Импорт", f"Архив не импортирован:\n{e}")
            return
        self.log(f"настройки и пресеты импортированы из {path} (пресетов: {info['presets']})")
        QMessageBox.information(self, "Импорт", "Настройки и пресеты импортированы.\n\n"
                                "Перезапустите ZapretAuto, чтобы они применились. "
                                "Текущие файлы сохранены в data/import-backup.")

    def pause(self, minutes: int):
        """Turn the bypass off for a while (e.g. a site that dislikes it) and back on automatically."""
        if self.busy or not self.runner.running:
            return
        self._expect_running = False
        self._health_fails = 0
        self.runner.stop()
        stats.record("stop")
        self._resume_at = time.time() + minutes * 60
        self.log(f"обход выключен на {minutes} мин")
        self.notify(f"Обход выключен на {minutes} минут, потом включится сам.")
        self.refresh()

    def cancel_busy(self):
        self._cancel = True
        self.btn_cancel.setEnabled(False)
        self.substatus.setText("Отменяю… (дождусь окончания текущей проверки)")

    def _game_running(self) -> bool:
        return bool(self.watcher and any(g.get("active") for g in self.watcher.games().values()))

    def check_site(self):
        """'Site does not open': test it, add to the bypass list, re-test, explain the outcome."""
        text, ok = QInputDialog.getText(self, "Сайт не открывается", "Адрес сайта (например example.com):")
        dom = re.sub(r"^(https?://)?([^/:?#]+).*$", r"\2", (text or "").strip()).lower()
        if not ok:
            return
        if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", dom):
            QMessageBox.information(self, "Проверка сайта",
                                    "Нужен домен вроде example.com (без пути и порта).")
            return
        def work(log):
            return _with_direct_path(lambda: _site_check(dom, self.runner.running))
        def done(msg):
            if msg:
                if msg.endswith(" [ip]"):  # IP-blocked: hand the domain over for the VPN's site list
                    msg = msg[:-5]
                    QApplication.clipboard().setText(dom)
                    msg += (f" Адрес «{dom}» скопирован, вставьте его в список сайтов раздельного "
                            "туннелирования вашего VPN.")
                self.log(msg)
                QMessageBox.information(self, "Проверка сайта", msg)
        self.log(f"проверяю {dom}…")
        self._run(work, done)

    def _health(self):
        """Background check of key services; two failed checks in a row -> re-pick automatically.
        Once an hour a short YouTube sample is added: the site may open while video is throttled."""
        if (self._health_running or self._locked_for_actions() or getattr(self, "_check_running", False)
                or not self.runner.running):
            return
        speed = time.time() - getattr(self, "_last_speed_check", 0) > 3600
        if speed:
            self._last_speed_check = time.time()
        self._health_running = True
        def done(res):
            self._health_running = False
            if not res or self.busy:
                return
            core = [v for k, v in res.items() if k in ("Discord", "YouTube", "Скорость YouTube")]
            stats.record("check", ok=all(core))
            self._last_check = (time.time(), all(core))
            self.set_chips(res)
            if all(core):
                self._health_fails = 0
                self._check_note = ""
                self._settle_rollback()
                self._telegram_hint(res)
                return
            self._health_fails += 1
            bad = ", ".join(k for k, v in res.items() if not v)
            self.log(f"проверка: не работает {bad} ({self._health_fails}/2)")
            self._next_health = time.time() + 60  # re-check soon
            if self._health_fails >= 2 and self.settings.get("auto_repick", True):
                self._health_fails = 0
                if self._maybe_rollback():
                    self._next_health = time.time() + 600
                    return
                wait = self._rollback_wait()
                if wait is not None:
                    self.log("новая стратегия ещё проверяется, откат или подбор после 5 минут")
                    self._next_health = time.time() + wait + 1
                    return
                if self._game_running():
                    if not self._repick_pending:
                        self._repick_pending = True
                        self.notify(f"Перестало работать: {bad}. "
                                              "Починю после игры, чтобы не прерывать матч.")
                    return
                if time.time() - self.settings.get("last_auto_repick", 0) < 6 * 3600:
                    self.log("автоподбор уже был недавно, жду, чтобы не дёргать обход")
                    return
                self.save(last_auto_repick=time.time())
                stats.record("repick", reason=bad)
                self.notify(f"Перестало работать: {bad}. Подбираю стратегию заново…")
                self._repair = True
                self.autopick()
        self._run(lambda log: tester.quick_check(light=True, speed=speed), done)  # no 1 MB test every 10 min

    def _settle_rollback(self):
        """Новая стратегия прошла проверку: откат больше не нужен. До 5 минут после подбора ждём
        следующей проверки, а не считаем ранний успех окончательным."""
        r = self.settings.get("rollback") or {}
        if not r:
            return
        if (r.get("engine") != self.engine or r.get("candidate") != self.settings.get("strategy")
                or not r.get("previous")):
            self.save(rollback={})
            return
        elapsed = time.time() - r.get("at", 0)
        if elapsed < ROLLBACK_MIN_DELAY:
            self._next_health = time.time() + (ROLLBACK_MIN_DELAY - elapsed) + 1
            return
        self.log("новая стратегия прошла проверку, откат не нужен")
        self.save(rollback={})

    def _maybe_rollback(self) -> bool:
        """Вернуть стратегию, которая работала до последнего подбора, если новая не проходит проверки.

        Полный повторный подбор не нужен: прежний выбор уже проверен и сохранён в settings. Откат
        срабатывает только через 5+ минут после подбора, если текущая стратегия всё ещё та же."""
        r = self.settings.get("rollback") or {}
        if not r or r.get("engine") != self.engine:
            return False
        if r.get("candidate") != self.settings.get("strategy") or not r.get("previous"):
            self.save(rollback={})
            return False
        elapsed = time.time() - r.get("at", 0)
        if elapsed < ROLLBACK_MIN_DELAY:
            return False  # новая стратегия ещё проверяется
        prev = r["previous"]
        self.log("новая стратегия не прошла проверку, возвращаю прежнюю рабочую")
        self.save(strategy=prev, rollback={},
                  **{self._auto_key(): r.get("previous_auto") or {}},
                  **{enginemod.STRATEGY_KEYS[self.engine]: prev})
        stats.record("rollback", to=prev.get("base", "?"))
        if self.start_runner():
            self.notify("Новая стратегия не подошла, вернул прежнюю рабочую.")
            return True
        self.log("прежняя стратегия тоже не запустилась, нужен новый подбор")
        return False

    def _rollback_wait(self) -> float | None:
        """Сколько осталось до 5 минут, если откат для текущей стратегии ещё не наступил по времени."""
        r = self.settings.get("rollback") or {}
        if (not r or r.get("engine") != self.engine or r.get("candidate") != self.settings.get("strategy")
                or not r.get("previous")):
            return None
        return max(0.0, ROLLBACK_MIN_DELAY - (time.time() - r.get("at", 0)))

    def _telegram_hint(self, res: dict):
        """Telegram gets its own answer: the bypass beats DPI on its sites, but not a block by IP address."""
        app, web = res.get("Telegram (приложение)"), res.get("Telegram (веб)")
        if app is not False:
            self._tg_advised = False
            return
        if getattr(self, "_tg_advised", False):
            return
        self._tg_advised = True
        # зонд WS идёт в Worker: это сетевой вызов до 4 с, а _telegram_hint выполняется в GUI-потоке
        def done(ws):
            msg = tester.telegram_hint(app, web, ws)
            if msg:
                self.log(msg)
        self._run(lambda log: tester.telegram_ws_alive(), done)

    def _network_changed(self):
        """Сеть сменилась: обновить подпись провайдера. Стратегию из старой сети не подставляем."""
        if not tester.vpn_active():
            self.fill_isp()

    def _vpn_off(self):
        """VPN switched off: Discord stays stuck on connections made through it until restarted."""
        if not self.settings.get("discord_after_vpn", True) or not self.runner.running:
            return
        from app import vpn
        def done(names):
            if names:
                self.log("VPN выключен, перезапустил Discord, чтобы он подключился через обход")
        self._run(lambda log: vpn.restart_discord(), done)

    def _tick(self):
        """Detect winws dying on its own (antivirus, driver conflict)."""
        now = time.time()
        self._ticks = getattr(self, "_ticks", 0) + 1
        resume = getattr(self, "_resume_at", 0)
        if resume and time.time() >= resume:
            self._resume_at = 0
            if not self.runner.running and not self.busy:
                self.start_runner()
                self.notify("Обход снова включён.")
        if (updater and self.settings.get("auto_update", True) and not self.busy
                and now >= getattr(self, "_next_update_check", now + 1) and not self._game_running()
                and not self._update_deferred(now)):
            self._next_update_check = now + UPDATE_EVERY  # the app runs for weeks: don't update only at start
            self.check_update()
        if self._ticks % 5 == 0:
            self.apply_theme()  # Windows light/dark switched: follow it live
            from app import runner as runner_mod
            if self.runner.running and not self.busy and runner_mod.stale(self.runner.unwatched):
                self.log("изменился список исключений, перезапускаю обход, чтобы он его учёл")
                self.start_runner()
        if self._ticks % 30 == 0 and self.runner.running and not self.busy:  # ~1 min: VPN may have moved
            from app import vpn
            def vpn_moved(ips):  # the list reloads by itself, the capture filter only on restart
                if ips is not None and ips != self.runner.vpn_ips and self.runner.running and not self.busy:
                    self.log("сменился сервер VPN, перезапускаю обход, чтобы не пропускать туннель через winws")
                    self.start_runner()
            self._run(lambda log: vpn.write_exclude(), vpn_moved)
        if now - self._last_tick > 60:  # timer is 2 s: a long gap means sleep/hibernate
            self.log("пробуждение после сна, перезапускаю обход")
            if self._expect_running and not self.busy:
                self.start_runner()
            self._next_health = now + 30
        self._last_tick = now
        if self._expect_running and not self.busy and not self.runner.running:
            stats.record("crash")
            self._crashes = [t for t in self._crashes if now - t < 600] + [now]
            if len(self._crashes) <= 3:
                from app import runner as runner_mod
                out = runner_mod.last_output(engine=self.engine)
                if runner_mod.windivert_service_error(out):  # драйвер не стартует: починка важнее перезапуска
                    self._repair_windivert()
                else:
                    why = runner_mod.explain(out)
                    self.log(f"winws завершился сам, перезапуск ({len(self._crashes)}/3)" + (f": {why}" if why else ""))
                    self.start_runner()
            else:
                self._expect_running = False
                self.error = "Обход постоянно падает. Проверьте антивирус и раздел «Диагностика»."
                self.log("winws падает слишком часто, автоперезапуск остановлен")
                self.notify(self.error)
                self._explain_failure()
        if self._repick_pending and not self.busy and not self._game_running():
            self._repick_pending = False
            self.log("игра закрыта, чиню обход")
            self.autopick()
        net = tester.egress_ip() if int(now) % 10 < 2 else self._net  # ~every 10 s; psutil-free (it leaked handles)
        if self._net is not None and net != self._net:
            self.log(f"сеть изменилась ({self._net} → {net}), проверю доступ")
            self._next_health = now + 20
            if net:
                self._network_changed()
        if net and net != self._net:
            vpn_now = tester.vpn_active()
            if self._vpn_was and not vpn_now:
                self._vpn_off()
            self._vpn_was = vpn_now
        self._net = net
        # read the file, not self.settings: update_ipset saves the time from a worker thread, and the window's
        # copy kept the old one, so the "weekly" download ran every hour
        if (not self.busy and now - getattr(self, "_ipset_try", 0) > 3600
                and now - tester.load_settings().get("ipset_updated", 0) > 7 * 86400):
            self._ipset_try = now  # weekly; retry hourly on failure
            from app import lists
            self.log("еженедельное обновление ipset…")
            def ipset_done(ok):
                if ok:
                    stats.record("ipset")  # winws re-reads ipset-all.txt by itself
            self._run(lambda log: lists.update_ipset(log), ipset_done)
        if self.isVisible() and self.tabs.currentIndex() in (0, self.tabs.indexOf(self.page_games)):
            self.fill_games()  # live ping / «играете» on the games page and the home card
        if now >= self._next_health:
            self._next_health = now + 600
            self._health()
        self.refresh()

    def _reap(self, w):
        """A worker finished: join its thread (frees the OS thread handle) and drop the QObject, the signal
        connections form a reference cycle that otherwise kept both alive (~2 handles per job, every minute)."""
        if w in self._workers:
            self._workers.remove(w)
        w.wait(1000)
        w.deleteLater()

    def _run(self, fn, done, line=None):
        """Start a Worker and keep a reference until its thread has finished."""
        w = Worker(fn)
        w.line.connect(line or self.log)
        w.done.connect(done)
        w.finished.connect(lambda: self._reap(w))
        self._workers.append(w)
        w.start()
        return w

    def check_access(self, notify: bool = False):
        if self._locked_for_actions():
            return  # подбор/обновление останавливает обход: проверка увидит его выключенным и соврёт
        if self._diag_running or self._fix_busy:
            return  # проверка доступа во время диагностики видит выключенный обход и врёт
        if getattr(self, "_check_running", False):  # уже идёт: второй прогон только испортил бы результат
            self._check_pending = True
            self._check_notify = bool(notify) or bool(getattr(self, "_check_notify", False))
            return
        self._check_running = True
        self.substatus.setText("Проверяю доступ…")
        self.btn_check_access.setEnabled(False)
        def done(res):
            self._check_running = False
            self.btn_check_access.setEnabled(True)
            if getattr(self, "_check_pending", False):
                self._check_pending = False
                pending_notify = self._check_notify
                self._check_notify = False
                self.check_access(pending_notify)  # изменения пришли во время прогона: проверяем заново
                return
            if not res:
                self._check_note = ("VPN не пускает трафик мимо себя, проверка невозможна, пока он включён"
                                    if tester.vpn_active() else "Не удалось проверить")
                self.substatus.setText(self._check_note)
                return
            txt = "   ".join(f"{k} {'✓' if ok else '✗'}" for k, ok in res.items())
            self.set_chips(res)
            self.log("проверка доступа: " + txt)
            self._check_note = "" if all(res.values()) else "Если что-то ✗, нажмите «Подобрать заново»"
            self._last_check = (time.time(), all(res.values()))
            self.substatus.setText(self._check_note or "Всё работает")
            if notify:  # asked from the tray menu: answer there too
                self.notify(txt)
        self._run(lambda log: tester.quick_check(), done)

    def _dns_servers(self, mode: str) -> list[str]:
        """Адреса для режима карточки DNS; пустой список значит «нечего ставить»."""
        if mode == "custom":
            text = self.dns_edit.text().replace(";", ",")
            return [x.strip() for x in text.split(",") if dns.valid_ip(x)]
        for name, ips, _doh in dns.RESOLVERS:
            if name == mode:
                return list(ips)
        return []

    def dns_apply(self):
        """Проверить и поставить DNS: авто-подбор лучшего, популярный из списка или свой."""
        if self._locked_for_actions() or getattr(self, "_check_running", False):
            return  # второе нажатие во время проверки не меняло бы DNS ещё раз
        mode = self.dns_combo.currentData()
        if mode == "provider":
            self.dns_restore()
            return
        servers = self._dns_servers(mode)
        if mode == "custom" and not servers:
            QMessageBox.warning(self, "DNS", "Укажите IPv4-адреса через запятую, например 1.1.1.1, 1.0.0.1")
            return
        self._dns_busy = True
        self.btn_dns_provider.setEnabled(False)
        self.btn_dns.setEnabled(False)
        self.btn_dns.setText("Проверяю…")
        name = self.dns_combo.currentText()  # читаем в GUI-потоке: из рабочего трогать виджеты нельзя
        def work(log):
            if mode == "auto":
                b = dns.best(log)
                if not b:
                    return False, ("Не нашёл рабочий DNS: похоже, провайдер не пускает внешние DNS "
                                   "(белые списки). Оставил как было."), [], ""
                if b["name"].startswith("Провайдер"):  # уже стоит: не превращаем DHCP в статику без нужды
                    return True, "DNS провайдера отвечает верно и быстрее всех: менять не нужно", [], \
                        "провайдер (лучший)"
                ok, msg = dns.apply(list(b["ips"]))
                return ok, (f"{b['name']}: {msg}" if ok else msg), (list(b["ips"]) if ok else []), \
                    f"{b['name']} (авто)"
            ok, msg = dns.apply(servers)
            return ok, msg, (servers if ok else []), name
        def done(res):
            ok, msg, cur, name = res or (False, "не удалось проверить DNS", [], "")
            self._dns_busy = False
            self.btn_dns_provider.setEnabled(True)
            self.btn_dns.setEnabled(True)
            self.btn_dns.setText("Проверить и применить")
            self.log("DNS: " + msg)
            if ok:
                self.save(dns_servers=cur, dns_name=name, dns_checked=time.time())
                self.fill_dns()
            QMessageBox.information(self, "DNS", msg)
        self._run(work, done)

    def dns_restore(self):
        """Вернуть DNS от провайдера (DHCP)."""
        if self._locked_for_actions() or getattr(self, "_check_running", False):
            return
        self._dns_busy = True
        self.btn_dns.setEnabled(False)
        self.btn_dns_provider.setEnabled(False)
        self.btn_dns_provider.setText("Возвращаю…")
        def done(res):
            ok, msg = res or (False, "не удалось вернуть DNS провайдера")
            self._dns_busy = False
            self.btn_dns.setEnabled(True)
            self.btn_dns_provider.setEnabled(True)
            self.btn_dns_provider.setText("Вернуть как у провайдера")
            self.log("DNS: " + msg)
            if ok:
                self.save(dns_servers=[], dns_name="", dns_mode="provider", dns_checked=time.time())
                i = self.dns_combo.findData("provider")
                if i >= 0 and self.dns_combo.currentIndex() != i:
                    self.dns_combo.setCurrentIndex(i)  # сохранит dns_mode через dns_mode_changed
                self.fill_dns()
            QMessageBox.information(self, "DNS", msg)
        self._run(lambda log: dns.restore(), done)

    def _dns_blocked_help(self):
        """Подбор не начинался из-за подмены DNS: починить DNS или подобрать всё равно."""
        box = QMessageBox(self)
        box.setWindowTitle("Подмена DNS")
        box.setText("Провайдер подменяет DNS, подбор стратегии отменён: на таких ответах он выбрал бы случайную "
                    "стратегию.")
        box.setInformativeText("Можно починить DNS (программа подберёт рабочий сервер для этой сети, включит DoH "
                               "в браузерах и запишет адреса в hosts) или подобрать без этого.")
        fix = box.addButton("Починить DNS и подобрать", QMessageBox.ButtonRole.AcceptRole)
        raw = box.addButton("Подобрать без DNS", QMessageBox.ButtonRole.RejectRole)
        box.addButton("Позже", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is fix:
            self._dns_repair_then_pick()
        elif box.clickedButton() is raw:
            self._pick_ignore_dns()

    def _dns_repair_then_pick(self):
        """Починить DNS и вернуться к подбору; если не вышло, предложить подбор без DNS."""
        self.busy = True
        self.busy_text = "Чиню DNS…"
        self.refresh()
        def work(log):
            msg = dns.repair(log)
            return msg, not diag.dns_poisoned(), dns.current()
        def done(res):
            self.busy = False
            msg, ok, cur = res or ("не удалось починить DNS", False, [])
            self.log("DNS: " + msg)
            if ok:
                self.save(dns_servers=cur, dns_name="починка DNS", dns_checked=time.time())
                self.fill_dns()
            self.refresh()
            if self.isVisible():
                QMessageBox.information(self, "DNS", msg)
            if ok:
                self.autopick()
            elif self.isVisible() and QMessageBox.question(
                    self, "DNS", "Починить DNS не удалось. Подобрать всё равно? Результат может быть случайным.") \
                    == QMessageBox.StandardButton.Yes:
                self._pick_ignore_dns()
        self._run(work, done)

    def _pick_ignore_dns(self):
        """Подобрать, не трогая DNS: пользователь предупреждён, результат может быть случайным."""
        self._pick_ignore = True
        try:
            self.autopick()
        finally:
            self._pick_ignore = False

    def _game_udp_wanted(self) -> bool:
        """A game was found: enable the game filter for TCP and UDP (some games log in over TCP high ports).
        Games the user keeps out of the bypass do not turn the game filter on."""
        excl = {x.lower() for x in self.settings.get("games_exclude", [])}
        return bool(self.watcher and any(g.get("ips") and exe not in excl
                                        for exe, g in self.watcher.games().items()))

    def toggle(self):
        if self._locked_for_actions() or getattr(self, "_check_running", False):
            return  # диагностика на время проверки выключает обход: включение посреди неё испортило бы результат
        self.error = ""
        self._resume_at = 0  # a manual on/off cancels a timed pause
        if self.runner.running:
            self._expect_running = False
            self._health_fails = 0
            self.runner.stop()
            stats.record("stop")
            self.set_chips({})
            self._check_note = ""
            self.log("остановлено")
            self.refresh()
        elif not self.start_runner() and not self.settings.get("strategy"):
            self.ask_autopick()

    def _auto_key(self, engine: str | None = None) -> str:
        """Settings key of the «Авто» result of an engine: 1.x and 2.0 must not restore each other's pick."""
        return f"auto_choice_{engine or self.engine}"

    def _auto_choice(self) -> dict | None:
        """Result of the last auto-pick of the active engine (a single strategy or a mix).

        A shared legacy `auto_choice` is honoured while the last pick is known to belong to this engine (or the
        owner is not recorded yet): old builds had one value for both engines, and using it after a switch restored
        the other engine's pick. Migration moves it to the per-engine key. Older still versions did not store it:
        then the current strategy counts as auto when it came from a pick (last_pick present) or is a mix."""
        c = self.settings.get(self._auto_key())
        if c:
            return c
        cur = self.settings.get("strategy")
        legacy = self.settings.get("auto_choice")
        owner = self.settings.get("last_pick_engine")
        if legacy and (owner is None or owner == self.engine):
            return legacy
        # last_pick is global, like the legacy auto_choice: it only vouches for the engine that made that pick.
        # Without this check a manual strategy of the other engine showed as «Авто» right after a switch.
        if (owner or "zapret1") != self.engine:
            return None
        return cur if cur and (self.settings.get("last_pick") or cur.get("picks")) else None

    def _store_strategy(self, choice: dict, auto: bool = False) -> None:
        """Save the active engine's strategy. `strategy` is what runs now, `strategy_<engine>` is what returns
        after switching away and back; auto=True also remembers the choice as this engine's «Авто»."""
        kw = {enginemod.STRATEGY_KEYS[self.engine]: choice}
        if auto:
            kw[self._auto_key()] = choice
        self.save(strategy=choice, **kw)

    def on_combo(self, i):
        if i == 0:
            auto = self._auto_choice()
            if not auto:
                QMessageBox.information(self, "ZapretAuto", "Стратегия ещё не подбиралась. "
                                        "Нажмите «Подобрать заново».")
                self.refresh()
                return
            self._store_strategy(auto, auto=True)
        else:
            self._store_strategy({"base": self.combo.itemText(i), "picks": {}})
        if self.settings.get("rollback"):
            self.save(rollback={})  # пользователь выбрал стратегию сам: прежняя больше не «предыдущая рабочая»
        if self.runner.running:
            self.start_runner()
        self.refresh()

    def reload_strategies(self):
        """Перечитать список активного движка: после добавления пресета он должен появиться сразу."""
        cur = self.combo.currentText()
        names = [s.name for s in enginemod.strategies_for(self.engine)]
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItem(AUTO)
        self.combo.addItems(names)
        self.combo.setCurrentIndex(max(self.combo.findText(cur), 0))
        self.combo.blockSignals(False)
        if not names and self.engine == enginemod.FLOWSEAL2:
            self.log("у Flowseal 2.0.0 нет разобранных стратегий: проверьте установку движка")
        base = (self.settings.get("strategy") or {}).get("base")
        if names and base and base not in names:  # файл пресета удалили мимо приложения: ссылка на него мертва
            self._store_strategy({})
            self.log(f"стратегия {base} больше не найдена: выберите другую в списке")

    def add_preset(self):
        """Свой general*.bat: файл не выполняется, а проверяется и копируется в data/presets."""
        if self.busy:
            return
        if self.engine == enginemod.FLOWSEAL2:
            QMessageBox.information(self, "Свой пресет", "Пресеты формата 1.x несовместимы с Flowseal 2.0.0. "
                                    "Для нового движка используйте встроенные стратегии.")
            return
        path, _ = QFileDialog.getOpenFileName(self, "Свой пресет стратегии", "", "Пресеты zapret (*.bat)")
        if not path:
            return
        try:
            name = strategies.import_preset(Path(path))
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Не получилось добавить пресет", str(e))
            return
        self.reload_strategies()
        self.log(f"пресет {name} добавлен: выберите его в списке стратегий")
        self.notify(f"Пресет {name} добавлен. Выберите его в списке стратегий.")

    def open_mix_page(self):
        """Ручной микс живёт на отдельной странице: в диалоге длинные группы наезжали друг на друга."""
        if self.engine == enginemod.FLOWSEAL2:
            msg = ("Ручной микс доступен только для Flowseal 1.10.4: пресеты 1.x несовместимы с 2.0.0. "
                   "Для 2.0.0 микс собирается автоматически во время подбора стратегии.")
            self.log(msg)
            if self.isVisible():
                QMessageBox.information(self, "Микс", msg)
            return
        c = self.settings.get("strategy") or {}
        self.page_mix.reload(c.get("base"), c.get("picks"))
        self.tabs.setCurrentWidget(self.page_mix)

    def on_mix_saved(self, name: str):
        """Микс сохранён пресетом: выбрать его в списке и включить, не открывая главную вручную."""
        if self.busy:  # идёт подбор: он всё равно перезапишет strategy= своим результатом
            self.log(f"микс {name} сохранён, но сейчас идёт подбор: выберите его после")
            return
        self.reload_strategies()
        i = self.combo.findText(name)
        if i < 0:  # файл записан, но не разобрался: молчать нельзя, winws на нём не запустится
            self.log(f"микс {name} сохранён, но в списке не появился: проверьте data/presets")
            return
        self.combo.setCurrentIndex(i)
        self.on_combo(i)
        self.log(f"ручной микс сохранён как {name}")

    @staticmethod
    def _preset_used(c: dict | None, name: str) -> bool:
        """Комбинация ссылается на пресет: он основа или замена одной из групп."""
        return bool(c) and (c.get("base") == name or name in (c.get("picks") or {}).values())

    @staticmethod
    def _without_preset(c: dict, name: str) -> dict | None:
        """Комбинация без ссылок на удалённый пресет. Заменённая группа снова берётся из основы, а если
        основой был он, комбинации больше нет."""
        if c.get("base") == name:
            return None
        picks = {g: n for g, n in (c.get("picks") or {}).items() if n != name}
        return {"base": c["base"], "picks": picks}

    def on_mix_deleted(self, name: str):
        """Пресет удалён: перечитать список и убрать ссылки на него из сохранённых комбинаций."""
        self.reload_strategies()
        auto = self.settings.get(self._auto_key())
        if auto and self._preset_used(auto, name):  # на него мог опираться «Авто» (результат подбора)
            self.save(**{self._auto_key(): self._without_preset(dict(auto), name) or {}})
        c = self.settings.get("strategy") or {}
        if not self._preset_used(c, name):
            self.refresh()
            return
        if c.get("base") != name:  # была замена группы: она снова берётся из основы
            self._store_strategy(self._without_preset(dict(c), name) or {})
            self.log(f"пресет {name} удалён: эта группа снова из основы")
            if self.runner.running and not self.busy:
                self.start_runner()
            self.refresh()
            return
        auto = self._auto_choice()
        if auto and auto.get("base") in {s.name for s in enginemod.strategies_for(self.engine)} \
                and not self._preset_used(auto, name):
            self._store_strategy(auto, auto=True)
            self.log(f"пресет {name} удалён, включена прежняя комбинация")
            if self.runner.running and not self.busy:
                self.start_runner()
        else:
            self._store_strategy({})
            if self.runner.running and not self.busy:
                self._expect_running = False
                self.runner.stop()
                stats.record("stop")
                self.set_chips({})
            self.log(f"пресет {name} удалён: обход остановлен, выберите стратегию в списке")
        self.refresh()

    def _report_actions(self) -> QMenu:
        """Меню отчёта: оба действия в одном месте, без двух похожих кнопок на странице диагностики."""
        m = QMenu(self.btn_report)
        m.addAction("Сохранить в zip…", self.save_report)
        m.addAction("Отправить разработчику…", lambda: self.send_report())
        return m

    def report_menu(self):
        """Открыть меню отчёта под кнопкой «Отчёт…»."""
        m = self._report_actions()
        try:
            m.exec(self.btn_report.mapToGlobal(QPoint(0, self.btn_report.height() + 4)))
        finally:
            m.deleteLater()  # a new QMenu per click was left for the app's lifetime (one per report)

    def on_checks_saved(self, cfg: dict):
        """Карточка «Проверки» изменилась: сохранить и обновить плашки (одним прогоном на серию правок)."""
        old = self.settings.get("checks") or {}
        if cfg == old:
            return
        self.save(checks=cfg)
        if cfg.get("hidden") != old.get("hidden"):
            self.log("проверки: плашки на главной изменены")
        self._checks_later()

    def _checks_later(self):
        """Одна проверка доступа на серию изменений: иначе каждый дописанный символ звал полный прогон."""
        t = getattr(self, "_checks_timer", None)
        if t is None:
            t = self._checks_timer = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self._check_after_edits)
        t.start(1200)

    def _check_after_edits(self):
        """Отложенная проверка: во время подбора не мешаем ему лишним трафиком."""
        if self.busy:
            self._checks_timer.start(3000)  # подбор закончится, тогда и проверим
            return
        self.check_access()

    def open_presets(self):
        import os
        paths.PRESETS.mkdir(parents=True, exist_ok=True)
        os.startfile(str(paths.PRESETS))

    def on_check(self, key, v):
        self.save(**{key: v})
        if key == "autostart":
            if v and not self.set_autostart(v) and self.isVisible():
                QMessageBox.information(self, "Автозапуск", "Автозапуск не включён.\n\n" +
                                        (getattr(self, "_autostart_error", "") or "Подробности в журнале."))
        elif key == "game_watch":
            self.start_watcher() if v else self.stop_watcher()
        elif key == "telegram":
            from app import lists
            self._run(lambda log: lists.set_telegram(v, log), lambda _: None)  # winws reloads the file itself
        elif key == "game_capture":
            if self.watcher:
                self.watcher.set_capture(v)
            if v:
                self._auto_enable_game_filter()  # a found game switches the game filter on once
            if self.runner.running and not self.busy:
                self.start_runner()  # the game ports leave/enter the capture filter only on restart
            self.fill_games()
        elif key in ("game_tcp", "game_udp", "auto_hostlist") and self.runner.running and not self.busy:
            self.start_runner()
        elif key == "games_web_bypass" and self.watcher:
            self.watcher.refresh_lists()  # ipset-exclude-games.txt: winws re-reads it live

    def on_ports(self, proto: str):
        """Save the game filter ports; a bad value is shown in red and not applied."""
        e = self.ports[proto]
        text = e.text().replace(" ", "")
        ok = not text or strategies.valid_ports(text)
        e.setProperty("error", "no" if ok else "yes")
        e.style().unpolish(e)
        e.style().polish(e)
        key = f"game_ports_{proto}"
        if not ok or text == (self.settings.get(key) or ""):
            return
        self.save(**{key: text})
        self.log(f"порты игр {proto.upper()}: {text or 'по умолчанию'}")
        if self.runner.running and not self.busy and self._game_flags()[0 if proto == "tcp" else 1]:
            self.start_runner()  # the filter ports are fixed at start

    @staticmethod
    def autostart_blocked_reason() -> str | None:
        """Почему нельзя создавать задачу автозапуска с правами администратора, или None.

        Задача регистрируется с RunLevel Highest. Если запускаемый файл лежит в папке, куда может писать обычный
        пользователь (портативная копия в профиле, Рабочий стол, временная папка), любой процесс этого
        пользователя может подменить exe и получить администратора при входе в Windows. Поэтому задача — только
        для установленной копии из защищённой системной папки (Program Files / Windows), не для портативной и
        не при запуске из исходников. ACL целевой папки отдельно не читаем: в Program Files есть ACE
        TrustedInstaller, из-за которого проверка «кто может писать» даёт ложное «может писать» даже там."""
        import os
        if not getattr(sys, "frozen", False):
            return ("автозапуск доступен только установленной версии ZapretAuto: задача с правами администратора "
                    "не создаётся для запуска из исходников. Установите программу в Program Files.")
        if paths.PORTABLE:
            return ("портативная копия не создаёт задачу автозапуска с правами администратора: из пользовательской "
                    "папки это небезопасно. Установите ZapretAuto в Program Files — или запускайте вручную.")
        root = Path(sys.executable).resolve().parent
        trusted = [Path(os.environ.get("ProgramFiles") or r"C:\Program Files"),
                   Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"),
                   Path(os.environ.get("SystemRoot") or r"C:\Windows")]
        if not any(root == t.resolve() or t.resolve() in root.parents for t in trusted):
            return ("программа запускается из папки, доступной для записи обычному пользователю, а задача "
                    "автозапуска создаётся с правами администратора: из такой папки это небезопасно. "
                    "Установите ZapretAuto в Program Files — или запускайте вручную.")
        return None

    @staticmethod
    def autostart_command() -> list[str]:
        """PowerShell that (re)creates the logon task. Not schtasks /Create: its defaults kill the task after 72 h
        (the app runs for weeks), don't start it on battery and stop it when a laptop is unplugged."""
        import os
        def q(s) -> str:
            return "'" + str(s).replace("'", "''") + "'"
        if getattr(sys, "frozen", False):
            exe, args = sys.executable, "--tray"
        else:
            exe, args = sys.executable, f'"{ROOT / "main.py"}" --tray'
        user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
        ps = (f"$a = New-ScheduledTaskAction -Execute {q(exe)} -Argument {q(args)}; "
              f"$t = New-ScheduledTaskTrigger -AtLogOn -User {q(user)}; "
              "$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
              "-ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew; "
              f"$p = New-ScheduledTaskPrincipal -UserId {q(user)} -LogonType Interactive -RunLevel Highest; "
              f"Register-ScheduledTask -TaskName {q(TASK)} -Action $a -Trigger $t -Settings $s -Principal $p "
              "-Force | Out-Null")
        return [diag.system_exe("powershell.exe"), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps]

    def _autostart_off(self):
        """Задачу не создали: не оставлять галочку и настройку включёнными."""
        try:
            self.save(autostart=False)
        except OSError as e:  # занятый settings.json не должен ронять старт программы
            self.log(f"не удалось сохранить настройку автозапуска: {e}")
        cb = getattr(self, "cb", {}).get("autostart")
        if cb is not None and cb.isChecked():
            cb.blockSignals(True)
            cb.setChecked(False)
            cb.blockSignals(False)

    def set_autostart(self, on: bool) -> bool:
        self._autostart_error = ""
        if on:
            blocked = self.autostart_blocked_reason()
            if blocked:
                self._autostart_error = blocked
                self.log("автозапуск не включён: " + blocked)
                self._autostart_off()
                return False
        cmd = (self.autostart_command() if on
               else [diag.system_exe("schtasks.exe"), "/Delete", "/F", "/TN", TASK])
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, creationflags=0x08000000,
                               env=diag.ps_env() if on else None)
        except OSError as e:
            self.log(f"автозапуск {'вкл' if on else 'выкл'}: не удалось запустить ({e})")
            if on:
                self._autostart_error = f"не удалось запустить PowerShell: {e}"
                self._autostart_off()
            return False
        ok = r.returncode == 0
        self.log(f"автозапуск {'вкл' if on else 'выкл'}: " + ("ок" if ok else (r.stderr or r.stdout).strip()))
        if on and not ok:
            self._autostart_error = (r.stderr or r.stdout).strip() or "PowerShell вернул ошибку"
            self._autostart_off()
        return ok

    def ask_autopick(self):
        self.show_window()
        if QMessageBox.question(
                self, "Первая настройка",
                "Нужно один раз подобрать стратегию под вашего провайдера.\n\n"
                "Это займёт 2-4 минуты. В это время Discord и YouTube могут ненадолго "
                "пропадать, это нормально. VPN на время подбора лучше выключить.\n\n"
                "Начать?") == QMessageBox.StandardButton.Yes:
            self.autopick()

    def autopick(self, *_):
        if self._locked_for_actions() or getattr(self, "_check_running", False):
            return
        vpn = tester.vpn_active()
        if vpn:
            from app import vpn as vpnmod
            if not vpnmod.bind_ip():
                QMessageBox.warning(self, "VPN", f"Активен VPN ({vpn}), и проверить сеть мимо него не получается. "
                                    "Отключите VPN на время подбора.")
                return
            self.log(f"VPN {vpn} включён, подбор пойдёт мимо него")
        self._expect_running = False
        self.runner.stop()
        self.busy = True
        self._check_note = ""
        self.busy_text = "Подбираю стратегию…"
        self.error = ""
        self.refresh()
        self.substatus.setText("Обычно 2-4 минуты. Обход на это время выключен.")
        self.tabs.setCurrentIndex(0)
        t_start = time.time()
        def line(t):
            self.log(t)
            m = re.match(r"\[(\d+)/(\d+)\]", t)
            if m:
                done, total = int(m.group(1)), int(m.group(2))
                # remaining fast strategies + до 5 финалистов по ROUNDS прогонов
                left = (time.time() - t_start) / done * (total - done + 5 * tester.ROUNDS)
                eta = f", осталось около {max(1, round(left / 60))} мин" if done >= 2 else ""
                self.substatus.setText(f"Проверено стратегий: {done} из {total}{eta}")
                self.progress.setRange(0, int(m.group(2)) + 4)
                self.progress.setValue(int(m.group(1)))
            elif t.startswith("Финальная"):
                self.substatus.setText("Финальная проверка лучших вариантов…")
                self.progress.setValue(self.progress.maximum() - 2)
        self._cancel, self._cancellable = False, True
        ignore = bool(getattr(self, "_pick_ignore", False) or self.settings.get("pick_ignore_dns", False))
        self._run(lambda log: tester.auto_pick(log, stop=lambda: self._cancel, ignore_dns=ignore,
                                               engine=self.engine),
                  self._autopick_done, line)

    def _autopick_done(self, res):
        self.busy = False
        before = (self.settings.get("strategy") or {})
        before_auto = self.settings.get(self._auto_key()) or {}
        before_pick = self.settings.get("last_pick")
        self.settings = tester.load_settings()
        after = self.settings.get("strategy") or {}
        if after:  # запомнить выбор именно для этого движка: при переключении он вернётся
            # «Авто» тоже своё у каждого движка: результат подбора 2.0.0 не должен вернуться на 1.10.4
            self._store_strategy(after, auto=bool(res))
        if self.settings.get("last_pick") != before_pick:
            self.save(last_pick_engine=self.engine)  # кому принадлежит общий last_pick (подсказка для «Авто»)
        if res and after != before:
            stats.record("switch", to=after.get("base", "?") + (" + микс" if after.get("picks") else ""))
        rollback = {}
        if res and after and before and after != before:
            # Новая стратегия уже запущена; через 5 минут проверка решит, оставлять ли её. Прежнюю
            # рабочую помним вместе с её «Авто», чтобы вернуть без нового полного подбора.
            rollback = {"engine": self.engine, "previous": before, "previous_auto": before_auto,
                        "candidate": after, "at": time.time()}
        if res:  # отмена/неудача не должна отменять откат, обещанный предыдущему подбору
            self.save(rollback=rollback)
            if rollback:
                self._next_health = time.time() + ROLLBACK_MIN_DELAY
        cancelled = self._cancel
        self._cancel = self._cancellable = False
        self.btn_cancel.setEnabled(True)
        self.log("автоподбор завершён" if res else ("подбор отменён" if cancelled else "автоподбор не дал результата"))
        if not res and not cancelled and tester.blocked_reason() == "dns":
            self.error = ""
            self._repair = False
            if self.settings.get("strategy"):  # autopick stopped the bypass: the pick never ran, bring it back
                self.start_runner()
            if self.isVisible():
                self._dns_blocked_help()
            else:  # never pop a dialog from an automatic repair behind the user's back
                self.notify("Подбор отменён: провайдер подменяет DNS. "
                                                    "Почините DNS в «Дополнительно», иначе стратегия случайна.")
            self.refresh()
            return
        if not res and not cancelled:
            self.error = "Подбор не удался, подробности в разделе «Журнал»."
        if getattr(self, "_repair", False):  # this pick was an automatic repair: tell how it ended
            self._repair = False
            self.notify(f"Обход починен: {self.describe()}" if res else
                                  "Починить автоматически не удалось, откройте окно программы")
        if res:
            self.start_runner()
            self._pick_summary()
            self.fill_history()
            self._offer_autostart()
            self.fill_isp()
        elif cancelled:
            if self.settings.get("strategy"):
                self.start_runner()
        else:
            self._no_pick_help()  # why did nothing work: allowlist network? another engine? then the report offer
        self.refresh()

    def _no_pick_help(self):
        """Nothing worked: check for an allowlist network before offering another engine or a report."""
        if time.time() - self.settings.get("white_checked", 0) < 6 * 3600 or tester.vpn_active():
            self._no_pick_fallback()  # checked recently (or VPN hides the real picture): don't probe again
            return
        self.log("подбор не помог, проверяю, не белые ли списки у провайдера…")
        def done(rep):
            self.save(white_checked=time.time())
            if (rep or {}).get("verdict") == "whitelist":
                self.log(whitelist.TEXT)
                self.notify(whitelist.TEXT)
                if self.isVisible():
                    QMessageBox.warning(self, "Белые списки", whitelist.TEXT)
                if self.settings.get("strategy"):
                    self.start_runner()
                return
            self._no_pick_fallback()
        self._run(lambda log: whitelist.check(), done)

    def _no_pick_fallback(self):
        """Nothing worked: offer a report (the other engine is chosen in the settings)."""
        if self.settings.get("strategy"):
            self.start_runner()
        self._offer_failed_report()

    def _offer_failed_report(self):
        if self.isVisible() and QMessageBox.question(
                self, "ZapretAuto", "Подбор не помог. Отправить отчёт разработчику?\n\nОткроется страница GitHub "
                "с готовым отчётом (версии и конец журнала, имя пользователя и IP скрыты). Нужен аккаунт GitHub.") \
                == QMessageBox.StandardButton.Yes:
            self.send_report()

    def _explain_failure(self):
        """Run diagnostics in the background and put the concrete cause into the status line."""
        def done(cause):
            if cause:
                self.error = "Обход не работает. " + cause
                self.log("причина: " + cause)
                self.notify(self.error)
                self.refresh()
        from app import runner as runner_mod
        out = runner_mod.last_output(engine=self.engine)
        if out:
            self.log("вывод обхода:\n" + out)  # winws' own words go to the log/report
        if runner_mod.windivert_service_error(out):  # служба драйвера: чиним и повторяем запуск
            self._repair_windivert()
            return
        cause = runner_mod.explain(out)
        if cause:  # winws said why: no need to guess from diagnostics
            done(cause)
            return
        self._run(lambda log: diag.first_problem(), done)

    def _repair_windivert(self):
        """WinDivert не смог открыть драйвер: починить службу и один раз повторить запуск."""
        now = time.time()
        if now - self._wd_repaired_at < 600:  # не долбим каждые 2 с: тут поможет только перезагрузка
            self._windivert_failed("Служба WinDivert не запускается. Перезагрузите компьютер: Windows завершит её "
                                   "удаление при загрузке.")
            return
        self._wd_repaired_at = now
        self._expect_running = False  # ждём починку, а не новый перезапуск на каждом тике
        self.log("служба WinDivert не запускается, чиню её сама")
        self._run(lambda log: diag.repair_windivert(), self._windivert_repaired)

    def _windivert_repaired(self, res):
        if not res:  # рабочий поток упал: без ответа состояние службы неизвестно
            self._windivert_failed("не удалось проверить службу WinDivert, подробности в журнале")
            return
        retry, text = res
        self.log("WinDivert: " + text.replace("\n", "; "))
        if retry and self.start_runner():
            self._crashes = []
            self.error = ""
            self.notify("Обход починен: служба WinDivert запущена")
            self.refresh()
            return
        self._windivert_failed(text)

    def _windivert_failed(self, text):
        self._expect_running = False
        self.error = "Обход не работает. " + text
        self.log("причина: " + text)
        self.notify(self.error)
        self.refresh()

    def _offer_autostart(self):
        """After the first successful setup: most people want the bypass to come up with Windows."""
        if self.settings.get("autostart") or self.settings.get("autostart_asked"):
            return
        self.save(autostart_asked=True)
        if QMessageBox.question(self, "ZapretAuto", "Готово! Запускать ZapretAuto вместе с Windows?\n\n"
                                "Программа будет тихо стартовать в трее, и Discord/YouTube заработают сразу "
                                "после включения компьютера.") == QMessageBox.StandardButton.Yes:
            self.cb["autostart"].setChecked(True)  # saves the setting and creates the task
