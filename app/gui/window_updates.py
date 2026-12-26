"""Обновление только самой программы ZapretAuto: проверка, установка."""
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from app.gui.shared import updater

from .window_base import WindowBase


class UpdatesMixin(WindowBase):
    def check_update(self, manual: bool = False):
        if updater:
            self.log("проверка обновлений ZapretAuto…")
            if manual:  # a click only checks
                self.lbl_upd.show()
                self.lbl_upd.setText("Проверяю…")
                self.btn_check.setEnabled(False)
            updater.app_check_async(lambda tag, newer: self.bridge.app_checked.emit(tag, newer))

    def _update_deferred(self, now: float) -> bool:
        """«Обновляться только в тишине»: put the update off while a call or a full-screen app runs, re-checking
        every 10 min; after a day of waiting it goes anyway (old versions break as upstream moves on)."""
        if not self.settings.get("quiet_updates"):
            return False
        since = getattr(self, "_deferred_since", 0) or now
        from app import quiet
        why = quiet.busy_reason() if now - since < 86400 else None
        if not why:
            self._deferred_since = 0
            return False
        if not getattr(self, "_deferred_since", 0):
            self.log(f"обновление отложено: {why}")
        self._deferred_since = since
        self._next_update_check = now + 600
        return True

    def _show_upd(self, text):
        self.lbl_upd.show()
        self.lbl_upd.setText(f"{text}. Проверено в {time.strftime('%H:%M')}.")
        self.btn_check.setEnabled(True)

    def on_app_checked(self, tag, newer):
        from app import __version__
        auto = self.settings.get("auto_update", True)
        install = bool(auto and newer and not getattr(self, "_app_updating", False))
        if install:
            if self.busy or self._game_running():  # a game/pick began during the check: not now
                self._next_update_check = time.time() + 600
                install = False
            elif self._update_deferred(time.time()):
                # The network request took a while: a call or a full-screen app may have started meanwhile.
                # «Обновляться только в тишине» must be checked right before the install, not only before the check.
                install = False
        self._show_upd(f"ZapretAuto {__version__}: " + (
            f"не удалось проверить ({getattr(updater, 'APP_CHECK_ERROR', '') or 'нет связи с GitHub'})" if not tag else
            f"найдена версия {tag}" + (", устанавливаю" if install else "") if newer else "последняя версия"))
        if not newer or getattr(self, "_app_updating", False):
            return
        self.log(f"доступна новая версия ZapretAuto: {tag}")
        if auto and not install:
            return
        if not auto and QMessageBox.question(
                self, "ZapretAuto", f"Установить ZapretAuto {tag}?") != QMessageBox.StandardButton.Yes:
            return
        def done(ok):
            self._app_updating = False
            if ok is True:  # installer replaces files and restarts the app
                self.notify(f"Устанавливаю версию {tag}, программа перезапустится…")
                QTimer.singleShot(1500, self.quit)
            else:
                self.log("самообновление не выполнено")
                self.lbl_upd.show()
                self.lbl_upd.setText(f"Не удалось установить ZapretAuto {tag}, подробности в журнале.")
        self._app_updating = True  # two checks at once downloaded and ran the installer twice
        self._run(lambda log: updater.app_update(log), done)
