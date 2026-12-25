"""Страницы окна: главная, игры, списки, диагностика, журнал, настройки."""
import html
import os
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from app import engine as enginemod
from app import logs, paths
from app.gui.shared import (
    AUTO,
    COLORS,
    FlowLayout,
    InputRow,
    Pages,
    PowerButton,
    Rail,
    SettingRow,
    StatusChip,
    Switch,
    TextLine,
    app_icon,
    fit_combo,
    gamewatch,
    init_fonts,
    lists,
    q,
    stats,
    strategies,
    style,
    tester,
    updater,
)

from .checks_box import ChecksBox
from .labels import group_name, short_name
from .mix_page import MixPage
from .window_base import WindowBase

if TYPE_CHECKING:
    pass

# Режимы DNS: «provider» и «auto» - особые, остальные совпадают с именами в app.dns.RESOLVERS
DNS_MODES = (
    ("От провайдера", "provider"),
    ("Авто (лучший)", "auto"),
    ("Cloudflare", "Cloudflare"),
    ("Google", "Google"),
    ("Quad9", "Quad9"),
    ("AdGuard", "AdGuard"),
    ("Яндекс (Basic)", "Яндекс"),
    ("Свой", "custom"),
)


class PagesMixin(WindowBase):
    def _build(self):
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setStyle("Fusion")
        init_fonts()
        self._light = None
        self.apply_theme(force=True)
        self.setObjectName("root")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        rail = Rail()
        outer.addWidget(rail)
        self.tabs = Pages(rail)
        outer.addWidget(self.tabs, 1)
        self.tabs.addTab(self._page_home(), "Главная", "home")
        self.page_games = self._page_games()
        self.tabs.addTab(self.page_games, "Игры", "games")
        self.page_mix = MixPage()
        self.tabs.addTab(self.page_mix, "Микс", "mix")
        self.page_mix.saved.connect(self.on_mix_saved)
        self.page_mix.deleted.connect(self.on_mix_deleted)
        self.tabs.addTab(self._page_settings(), "Настройки", "settings")
        self.tabs.addTab(self._page_diag(), "Диагностика", "diag")
        log = self._page_log()
        self.tabs.addTab(log, "Журнал", "log")
        self.tabs.currentChanged.connect(lambda i: self.fill_stats() if self.tabs.widget(i) is log else None)
        self.tabs.currentChanged.connect(lambda i: self.fill_games() if self.tabs.widget(i) is self.page_games
                                         else None)
        lists_page = self._page_lists()
        self.tabs.addTab(lists_page, "Списки", "lists")
        self.tabs.currentChanged.connect(lambda i: self.page_mix.reload_keep()
                                         if self.tabs.widget(i) is self.page_mix else None)
        from PySide6.QtGui import QKeySequence, QShortcut
        for i in range(self.tabs.count()):  # keyboard navigation for the rail
            shortcut = QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self)
            shortcut.activated.connect(lambda i=i: self.tabs.setCurrentIndex(i)
                                       if not self.tabs.rail.buttons[i].isHidden() else None)
        self.tab_lists = self.tabs.indexOf(lists_page)
        self.load_list()
        self.set_advanced(bool(self.settings.get("show_advanced")), save=False)
        self._update_version_label()
        if not updater:
            self.btn_check.setEnabled(False)
        if not gamewatch:
            self.cb["game_watch"].setEnabled(False)
        self.fill_games()  # home games card text, also when watching is off
        self._sync_engine_ui()

    @staticmethod
    def _page(margins=(20, 16, 20, 16)) -> tuple[QWidget, QVBoxLayout]:
        w = q(QWidget(), objectName="page")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(*margins)
        lay.setSpacing(10)
        return w, lay

    @staticmethod
    def _header(lay: QVBoxLayout, title: str, text: str = "") -> None:
        lay.addWidget(q(QLabel(title), objectName="h1"))
        if text:
            lay.addWidget(q(QLabel(text), objectName="muted", wordWrap=True))
        lay.addSpacing(4)

    def _page_home(self) -> QWidget:
        page, lay = self._page()
        hero = QHBoxLayout()
        hero.setSpacing(18)
        self.btn_toggle = PowerButton()
        self.btn_toggle.setToolTip("Включить или выключить обход блокировок")
        self.btn_toggle.clicked.connect(self.toggle)
        hero.addWidget(self.btn_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(4)
        col.addStretch()
        # имя стратегии и текст ошибки приходят из файлов: HTML в них не разметка, а данные
        self.status = q(QLabel(), objectName="title", textFormat=Qt.TextFormat.PlainText)
        self.substatus = q(TextLine(), objectName="sub", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        col.addWidget(self.status)
        srow = QHBoxLayout()
        srow.setSpacing(6)
        srow.setContentsMargins(0, 0, 0, 0)
        srow.addWidget(self.substatus, 0, Qt.AlignmentFlag.AlignBottom)
        # «?» рядом с комбинацией: подсказка при наведении и по нажатию, без отдельного окна
        self.btn_desc_help = QToolButton()
        self.btn_desc_help.setText("?")
        self.btn_desc_help.setAutoRaise(True)
        self.btn_desc_help.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_desc_help.setFixedSize(20, 20)
        self.btn_desc_help.setAccessibleName("Стратегии в комбинации")
        self.btn_desc_help.clicked.connect(self.show_strategy_help)
        srow.addWidget(self.btn_desc_help, 0, Qt.AlignmentFlag.AlignBottom)
        srow.addStretch(1)
        col.addLayout(srow)
        self.chips = FlowLayout()
        col.addStretch()
        hero.addLayout(col, 1)
        acts = QVBoxLayout()
        acts.setSpacing(6)
        acts.addStretch()
        self.btn_check_access = q(QPushButton("Проверить доступ"), objectName="tonal")
        self.btn_check_access.setToolTip("Проверить, открываются ли Discord, YouTube, голосовой чат и Telegram "
                                         "прямо сейчас")
        self.btn_check_access.clicked.connect(lambda: self.check_access())
        self.btn_site = QPushButton("Сайт не открывается…")
        self.btn_site.setToolTip("Проверить конкретный сайт и, если поможет, добавить его в обход")
        self.btn_site.clicked.connect(self.check_site)
        self.btn_app = q(QPushButton("Программа не работает…"), objectName="text")
        self.btn_app.setToolTip("Программа (Spotify, лаунчер, мод игры…) работает без обхода, а с обходом нет? "
                                "Укажите её exe, обход перестанет трогать её серверы")
        self.btn_app.clicked.connect(self.exclude_app)
        self.btn_cancel = q(QPushButton("Отменить подбор"), objectName="text")
        self.btn_cancel.setToolTip("Остановить подбор; обход вернётся к прежней стратегии")
        self.btn_cancel.clicked.connect(self.cancel_busy)
        self.btn_cancel.hide()
        for b in (self.btn_check_access, self.btn_site, self.btn_app, self.btn_cancel):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            acts.addWidget(b)
        acts.addStretch()
        hero.addLayout(acts)
        lay.addLayout(hero)
        lay.addLayout(self.chips)  # own full-width row: next to the action buttons they got squeezed and clipped
        self.progress = q(QProgressBar(), objectName="thin")
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 0)
        self.progress.hide()
        lay.addWidget(self.progress)
        grid = QHBoxLayout()
        grid.setSpacing(10)
        card = q(QFrame(), objectName="card")
        card.setMinimumHeight(170)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 14)
        cl.setSpacing(8)
        cl.addWidget(q(QLabel("Стратегия"), objectName="h2"))
        self.combo = fit_combo(QComboBox())
        self.combo.setToolTip("«Авто», результат подбора. Можно выбрать стратегию вручную.")
        self.combo.addItem(AUTO)
        self.combo.addItems([s.name for s in enginemod.strategies_for(self.engine)])
        self.combo.activated.connect(self.on_combo)
        cl.addWidget(self.combo)
        # провайдер приходит из ipinfo.io, это данные, а не разметка
        self.lbl_isp = q(QLabel(), objectName="muted", wordWrap=True, textFormat=Qt.TextFormat.PlainText)  # ISP + shared base
        self.lbl_isp.hide()
        cl.addWidget(self.lbl_isp)
        self.btn_auto = q(QPushButton("Подобрать заново"), objectName="primary")
        self.btn_auto.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_auto.setToolTip("Проверить все стратегии на Discord, YouTube и голосе и собрать лучшую "
                                 "комбинацию. Занимает 2-4 минуты, обход на это время выключен.")
        self.btn_auto.clicked.connect(self.autopick)
        row = QHBoxLayout()
        row.addWidget(self.btn_auto)
        self.btn_mix = q(QPushButton("Собрать микс вручную…"), objectName="text")
        self.btn_mix.setToolTip("Взять Discord из одной стратегии, YouTube из другой, игры из третьей. "
                                "Откроется страница «Микс», результат сохранится пресетом «свой: …».")
        self.btn_mix.clicked.connect(self.open_mix_page)
        row.addWidget(self.btn_mix)
        row.addStretch()
        cl.addLayout(row)
        cl.addStretch()
        grid.addWidget(card, 1)
        games = q(QFrame(), objectName="card")
        games.setMinimumHeight(170)
        gl = QVBoxLayout(games)
        gl.setContentsMargins(14, 12, 14, 14)
        gl.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(q(QLabel("Игры"), objectName="h2"))
        top.addStretch()
        more = q(QPushButton("Все игры"), objectName="text")
        more.setCursor(Qt.CursorShape.PointingHandCursor)
        more.clicked.connect(lambda: self.tabs.setCurrentWidget(self.page_games))
        top.addWidget(more)
        gl.addLayout(top)
        self.lbl_games = q(QLabel(), objectName="muted", wordWrap=True, textFormat=Qt.TextFormat.RichText)
        gl.addWidget(self.lbl_games)
        gl.addStretch()
        grid.addWidget(games, 1)
        lay.addLayout(grid)
        recent = q(QFrame(), objectName="card")
        recent.setMinimumHeight(120)  # как у соседних карточек, иначе полоска в две строки
        rl = QVBoxLayout(recent)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.setSpacing(4)
        rl.addWidget(q(QLabel("Последние события"), objectName="h2"))
        self.lbl_recent = q(QLabel("Пока ничего не происходило."), objectName="muted", wordWrap=True, textFormat=Qt.TextFormat.PlainText)  # строки журнала, данные, не HTML
        self.lbl_recent.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rl.addWidget(self.lbl_recent)
        rl.addStretch()
        lay.addWidget(recent)
        lay.addStretch(1)  # карточка по содержимому: растянутая пустая карточка выглядела недоделанной
        return page

    def _page_games(self) -> QWidget:
        page, lay = self._page()
        self._header(lay, "Игры", "Запущенные игры находятся сами: программа собирает их серверы и включает для них "
                                  "обход. Серверы входа и лаунчеров обход не трогает. Галочка «Обход», для серверов "
                                  "этой игры; снятая галочка оставляет игру в списке, но вне обхода.")
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Игра", "Серверов", "Пинг", "Статус", "Обход"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hh.resizeSection(2, 80)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hh.resizeSection(3, 110)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        hh.resizeSection(4, 64)
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_games_menu)
        self.games_empty = q(QLabel(), objectName="empty", alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True)
        lay.addWidget(self.games_empty, 1)
        lay.addWidget(self.table, 1)
        r = QHBoxLayout()
        r.setSpacing(8)
        b2 = q(QPushButton("Добавить игру…"), objectName="tonal")
        b2.setToolTip("Выбрать exe игры вручную, если она не нашлась сама")
        b2.clicked.connect(self.add_game)
        self.btn_game_profile = q(QPushButton("Профиль игры…"), objectName="tonal")
        self.btn_game_profile.setToolTip("Свои порты, домены серверов и обход сайтов выбранной игры")
        self.btn_game_profile.clicked.connect(self.edit_game_profile)
        b4 = q(QPushButton("Поделиться адресами…"), objectName="text")
        b4.setToolTip("Отправить найденные серверы игр в общую базу: у других игра заработает с первого запуска. "
                      "Отправляются только адреса серверов, без вашего IP. Нужен аккаунт GitHub.")
        b4.clicked.connect(self.share_games)
        self.table.itemChanged.connect(self._on_game_check)  # «Обход»: a checkbox per game
        r.addWidget(b2)
        r.addWidget(self.btn_game_profile)
        r.addStretch()
        r.addWidget(b4)
        lay.addLayout(r)
        return page

    def _page_settings(self) -> QWidget:
        page, lay = self._page((20, 16, 20, 0))
        self._header(lay, "Настройки")
        area = q(QScrollArea(), widgetResizable=True)
        body = q(QWidget(), objectName="page")
        self.box_settings = body  # disabled while busy: a toggle would restart winws mid-pick
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 8, 24)
        bl.setSpacing(0)
        # карточки добавляют строки уже после постройки окна: без этого QScrollArea сожмёт тело ниже
        # минимума и строки наедут друг на друга (как было на странице «Микс»)
        bl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        s = self.settings
        self.cb = {}
        groups = {}
        for sec, title in (("main", "Основное"), ("adv", "Дополнительно")):
            if sec == "adv":
                self.btn_adv = q(QPushButton(), objectName="section")  # тот же вид, что у подписей секций
                self.btn_adv.setCursor(Qt.CursorShape.PointingHandCursor)
                self.btn_adv.clicked.connect(lambda: self.set_advanced(not self.adv_box.isVisible()))
                bl.addWidget(self.btn_adv, 0, Qt.AlignmentFlag.AlignLeft)
            box = q(QFrame(), objectName="group")
            gl = QVBoxLayout(box)
            gl.setContentsMargins(4, 4, 4, 4)
            gl.setSpacing(0)
            if sec == "main":
                bl.addWidget(q(QLabel(title), objectName="section"))
            bl.addWidget(box)
            groups[sec] = gl
            if sec == "adv":
                self.adv_box = box
        for key, title, text, default, sec in self.SETTINGS:
            sw = Switch()
            sw.setChecked(bool(s.get(key, default)))
            sw.setAccessibleName(title)
            sw.setToolTip(text)  # short description on hover
            sw.toggled.connect(lambda v, k=key: self.on_check(k, v))
            self.cb[key] = sw
            groups[sec].addWidget(SettingRow(title, text, sw))
        # выбор движка: 1.10.4 остаётся рядом, 2.0.0 ставится отдельно и включается вручную
        lbl_engine = q(QLabel("Движок"), objectName="section")
        ebox = q(QFrame(), objectName="group")
        el = QVBoxLayout(ebox)
        el.setContentsMargins(16, 14, 16, 16)
        el.setSpacing(8)
        self.engine_combo = fit_combo(QComboBox())
        self.engine_combo.setToolTip("Какой обход запускать. 1.10.4 стабильный, 2.0.0 новый (winws2 + Lua). "
                                     "Переключение перезапускает обход.")
        for e in enginemod.ENGINES:
            suffix = "winws2 + Lua" if e == enginemod.FLOWSEAL2 else "winws"
            self.engine_combo.addItem(f"{enginemod.TITLES[e]} ({suffix})", e)
        idx = self.engine_combo.findData(self.engine)
        self.engine_combo.setCurrentIndex(max(idx, 0))
        self.engine_combo.currentIndexChanged.connect(lambda _i: self.on_engine_choice())
        el.addWidget(InputRow("Движок", "1.10.4 и 2.0.0 не работают одновременно. Вернуться можно в любой момент.",
                              self.engine_combo, width=320))
        self.lbl_engine = q(QLabel(), objectName="muted", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        el.addWidget(self.lbl_engine)
        erow = QHBoxLayout()
        erow.setSpacing(8)
        self.btn_engine = q(QPushButton("Переключить"), objectName="primary")
        self.btn_engine.clicked.connect(self._engine_action)
        self.btn_engine.setToolTip("Переключить движок. Flowseal 2.0.0 уже в комплекте; обновлений zapret нет")
        erow.addWidget(self.btn_engine)
        erow.addStretch()
        el.addLayout(erow)
        at = bl.indexOf(self.btn_adv)  # движок сразу после «Основного», до длинного «Дополнительно»
        if at < 0:
            at = bl.count()
        bl.insertWidget(at, lbl_engine)
        bl.insertWidget(at + 1, ebox)
        self.ports = {}
        for proto, default in (("tcp", strategies.GAME_TCP), ("udp", strategies.GAME_UDP)):
            e = q(QLineEdit(s.get(f"game_ports_{proto}") or ""), placeholderText=default)
            e.editingFinished.connect(lambda p=proto: self.on_ports(p))
            self.ports[proto] = e
            groups["adv"].addWidget(InputRow(
                f"Порты игр, {proto.upper()}",
                f"Какие порты {proto.upper()} обходить для игр (когда обход для игр включён). Через запятую, "
                f"диапазоны через дефис. Пусто, по умолчанию: {default}"
                + (" (1935 пропущен, трансляции OBS)." if proto == "tcp" else "."), e))
        prow = QHBoxLayout()
        prow.setContentsMargins(12, 8, 8, 8)
        prow.setSpacing(8)
        self.btn_preset_add = q(QPushButton("Добавить пресет…"), objectName="tonal")
        self.btn_preset_add.setToolTip("Свой general*.bat из Flowseal: файл проверится, скопируется в data/presets "
                                       "и появится в списке стратегий как «свой: …». Обновление программы его не тронет.")
        self.btn_preset_add.clicked.connect(self.add_preset)
        self.btn_presets_open = q(QPushButton("Открыть папку пресетов"), objectName="text")
        self.btn_presets_open.setToolTip("Папка data/presets: можно положить .bat туда вручную")
        self.btn_presets_open.clicked.connect(self.open_presets)
        prow.addWidget(self.btn_preset_add)
        prow.addWidget(self.btn_presets_open)
        prow.addStretch()
        groups["adv"].addLayout(prow)
        bl.addWidget(q(QLabel("Проверки"), objectName="section"))
        self.checks_box = ChecksBox()  # своя карточка, а не внутри «Дополнительно»: иначе её не найти
        self.checks_box.changed.connect(self.on_checks_saved)
        bl.addWidget(self.checks_box)
        bl.addWidget(q(QLabel("DNS"), objectName="section"))
        dbox = q(QFrame(), objectName="group")
        dl = QVBoxLayout(dbox)
        dl.setContentsMargins(16, 14, 16, 16)
        dl.setSpacing(8)
        self.dns_combo = fit_combo(QComboBox())
        self.dns_combo.setToolTip("Какой DNS ставить системе. «Авто» проверяет популярные и DNS провайдера и "
                                  "выбирает самый быстрый среди тех, кто не подменяет ответы")
        for label, mode in DNS_MODES:
            self.dns_combo.addItem(label, mode)
        idx = self.dns_combo.findData(s.get("dns_mode", "provider"))
        self.dns_combo.setCurrentIndex(max(idx, 0))
        self.dns_combo.currentIndexChanged.connect(lambda _i: self.dns_mode_changed())
        dl.addWidget(InputRow("DNS", "Резолвер для всей системы. «От провайдера» вернёт автоматические настройки.",
                              self.dns_combo, width=240))
        self.dns_edit = q(QLineEdit(s.get("dns_custom") or "", placeholderText="1.1.1.1, 1.0.0.1"))
        self.dns_edit.setToolTip("Свои серверы через запятую, только IPv4")
        self.dns_custom_row = InputRow("Свой DNS", "Адреса через запятую, например 1.1.1.1, 1.0.0.1", self.dns_edit)
        self.dns_custom_row.setVisible(self.dns_combo.currentData() == "custom")
        dl.addWidget(self.dns_custom_row)
        self.lbl_dns = q(QLabel(), objectName="muted", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        dl.addWidget(self.lbl_dns)
        sw = Switch()
        sw.setChecked(bool(s.get("pick_ignore_dns", False)))
        sw.setAccessibleName("Подбирать при подмене DNS")
        sw.setToolTip("Подбор идёт, даже если провайдер подменяет DNS. Результат может быть случайным: лучше "
                      "сначала починить DNS")
        sw.toggled.connect(lambda v: self.on_check("pick_ignore_dns", v))
        self.cb["pick_ignore_dns"] = sw
        dl.addWidget(SettingRow("Подбирать при подмене DNS",
                                "Подбор идёт, даже если провайдер подменяет DNS. Результат может быть случайным: "
                                "лучше сначала починить DNS", sw))
        drow = QHBoxLayout()
        drow.setSpacing(8)
        self.btn_dns = q(QPushButton("Проверить и применить"), objectName="primary")
        self.btn_dns.setToolTip("Проверить резолверы и поставить выбранный")
        self.btn_dns.clicked.connect(self.dns_apply)
        self.btn_dns_provider = q(QPushButton("Вернуть как у провайдера"), objectName="tonal")
        self.btn_dns_provider.setToolTip("Вернуть автоматические настройки DNS (DHCP)")
        self.btn_dns_provider.clicked.connect(self.dns_restore)
        drow.addWidget(self.btn_dns)
        drow.addWidget(self.btn_dns_provider)
        drow.addStretch()
        dl.addLayout(drow)
        bl.addWidget(dbox)
        bl.addWidget(q(QLabel("Обновления"), objectName="section"))
        upd = q(QFrame(), objectName="group")
        ul = QVBoxLayout(upd)
        ul.setContentsMargins(16, 14, 16, 16)
        ul.setSpacing(10)
        self.lbl_ver = q(QLabel(), objectName="rowTitle")
        ul.addWidget(self.lbl_ver)
        self.lbl_upd = q(QLabel(), objectName="muted", wordWrap=True, textFormat=Qt.TextFormat.PlainText)  # тег релиза, данные
        ul.addWidget(self.lbl_upd)
        self.lbl_upd.hide()  # shown once there is a result: an empty line left a gap
        r = QHBoxLayout()
        r.setSpacing(8)
        self.btn_check = q(QPushButton("Проверить обновления"), objectName="tonal")
        self.btn_check.setToolTip("Проверить, есть ли новая версия ZapretAuto")
        self.btn_check.clicked.connect(lambda: self.check_update(manual=True))
        r.addWidget(self.btn_check)
        r.addStretch()
        ul.addLayout(r)
        bl.addWidget(upd)
        bl.addWidget(q(QLabel("Резервная копия"), objectName="section"))
        bbox = q(QFrame(), objectName="group")
        blay = QVBoxLayout(bbox)
        blay.setContentsMargins(16, 14, 16, 16)
        blay.setSpacing(8)
        blay.addWidget(q(QLabel("Настройки и свои пресеты одним zip-файлом: для переустановки или другого ПК. "
                                "При импорте текущие файлы сохраняются в data/import-backup."),
                         objectName="muted", wordWrap=True))
        brow = QHBoxLayout()
        brow.setSpacing(8)
        self.btn_export_backup = q(QPushButton("Экспортировать настройки и пресеты"), objectName="tonal")
        self.btn_export_backup.setToolTip("Сохранить settings.json и файлы из data/presets в zip")
        self.btn_export_backup.clicked.connect(self.export_backup)
        self.btn_import_backup = q(QPushButton("Импортировать"), objectName="tonal")
        self.btn_import_backup.setToolTip("Восстановить настройки и пресеты из zip; применится после перезапуска")
        self.btn_import_backup.clicked.connect(self.import_backup)
        brow.addWidget(self.btn_export_backup)
        brow.addWidget(self.btn_import_backup)
        brow.addStretch()
        blay.addLayout(brow)
        bl.addWidget(bbox)
        bl.addStretch(1)
        area.setWidget(body)
        lay.addWidget(area, 1)
        self.fill_dns()
        return page

    def fill_dns(self):
        """Что стоит сейчас: из сохранённого результата, без PowerShell на каждый тик."""
        cur = self.settings.get("dns_servers") or []
        name = self.settings.get("dns_name") or ""
        if cur:
            text = ", ".join(cur) + (f" ({name})" if name else "")
        elif self.settings.get("dns_checked"):
            text = "как у провайдера (DHCP)"  # так решила программа; что стоит на самом деле, видно в диагностике
        else:
            text = "этой программой не менялся"
        self.lbl_dns.setText("Сейчас: " + text)

    def dns_mode_changed(self):
        mode = self.dns_combo.currentData()
        self.dns_custom_row.setVisible(mode == "custom")
        self.save(dns_mode=mode)

    def _page_diag(self) -> QWidget:
        page, lay = self._page()
        self._header(lay, "Диагностика", "Поиск частых причин, по которым обход не работает: конфликтующие "
                                         "программы, зависший драйвер, подмена DNS и другое.")
        drow = QHBoxLayout()
        drow.setSpacing(8)
        self.btn_diag = q(QPushButton("Найти проблемы"), objectName="primary")
        self.btn_diag.clicked.connect(self.run_diag)
        drow.addWidget(self.btn_diag)
        self.btn_fix_all = q(QPushButton("Исправить все"), objectName="tonal")
        self.btn_fix_all.setToolTip("Выполнить по очереди все найденные исправления и проверить обход заново. "
                                    "Пока одно исправление идёт, остальные кнопки ждут.")
        self.btn_fix_all.setEnabled(False)  # пока проверок не было, исправлять нечего
        self.btn_fix_all.clicked.connect(self.fix_all)
        drow.addWidget(self.btn_fix_all)
        self.btn_report = q(QPushButton("Отчёт…"), objectName="tonal")
        self.btn_report.setToolTip("Собрать журнал, диагностику и настройки в zip или открыть страницу отправки "
                                   "на GitHub. Имя пользователя Windows в отчёте скрыто.")
        self.btn_report.clicked.connect(self.report_menu)
        drow.addWidget(self.btn_report)
        drow.addStretch()
        lay.addLayout(drow)
        self.diag_hint = q(QLabel("Пока не проверяли. «Найти проблемы» занимает пару секунд; для проверки белых "
                                   "списков обход ненадолго останавливается и потом включается сам."),
                           objectName="muted", wordWrap=True)
        lay.addWidget(self.diag_hint)
        self.diag_table = QTableWidget(0, 3)
        self.diag_table.setHorizontalHeaderLabels(["Проверка", "Результат", ""])
        hh = self.diag_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hh.resizeSection(2, 124)  # room for «Исправить»: ResizeToContents ignored cell widgets and clipped it
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.diag_table.verticalHeader().hide()
        self.diag_table.verticalHeader().setMinimumSectionSize(40)  # fits the «Исправить» button
        self.diag_table.setShowGrid(False)
        self.diag_table.setWordWrap(True)
        self.diag_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self.diag_table, 1)
        return page

    def _page_log(self) -> QWidget:
        page, lay = self._page()
        self._header(lay, "Журнал")
        stats = q(QFrame(), objectName="card")
        sl = QVBoxLayout(stats)
        sl.setContentsMargins(20, 14, 20, 14)
        self.lbl_stats = q(QLabel(), wordWrap=True, textFormat=Qt.TextFormat.RichText)
        sl.addWidget(self.lbl_stats)
        lay.addWidget(stats)
        lay.addWidget(q(QLabel("Последние подборы"), objectName="section"))
        self.hist_combo = fit_combo(QComboBox())
        self.hist_combo.setAccessibleName("История подборов")
        self.hist_combo.setToolTip("Последние 10 подборов: движок, результат и почему выбран этот вариант")
        self.hist_combo.currentIndexChanged.connect(lambda _i: self._show_history())
        lay.addWidget(self.hist_combo)
        self.hist_detail = q(QLabel(), objectName="muted", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        lay.addWidget(self.hist_detail)
        self.logbox = q(QPlainTextEdit(), readOnly=True)
        self.logbox.setMaximumBlockCount(5000)  # runs for weeks: keep the widget small
        self.logbox.setPlaceholderText("Пока ничего не записано: программа пишет сюда запуски, проверки и подбор.")
        old = logs.tail()
        if old:
            self.logbox.setPlainText(old)
        lay.addWidget(self.logbox, 1)
        lrow = QHBoxLayout()
        lrow.setSpacing(8)
        b_logs_open = q(QPushButton("Открыть папку журналов"), objectName="text")
        b_logs_open.setToolTip("Открыть папку с файлами zapretauto.log в проводнике")
        b_logs_open.clicked.connect(self.open_logs)
        b_logs_copy = q(QPushButton("Скопировать журнал"), objectName="text")
        b_logs_copy.setToolTip("Скопировать текст из блока журнала в буфер обмена")
        b_logs_copy.clicked.connect(self.copy_log)
        lrow.addWidget(b_logs_open)
        lrow.addWidget(b_logs_copy)
        lrow.addStretch()
        lay.addLayout(lrow)
        self.fill_history()
        return page

    def open_logs(self):
        logs.LOG_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(logs.LOG_DIR))

    def copy_log(self):
        QApplication.clipboard().setText(self.logbox.toPlainText())
        self.log("журнал скопирован в буфер обмена")

    def fill_history(self):
        """Заполнить список последних подборов. Первый пункт — самый свежий."""
        combo, detail = getattr(self, "hist_combo", None), getattr(self, "hist_detail", None)
        if combo is None or detail is None:
            return
        hist = self.settings.get("pick_history")
        hist = [e for e in (hist if isinstance(hist, list) else []) if isinstance(e, dict)]
        combo.blockSignals(True)
        combo.clear()
        if not hist:
            combo.addItem("Подборов ещё не было")
            combo.setEnabled(False)
            detail.setText("После первого подбора здесь появится объяснение, почему выбрана стратегия.")
        else:
            for e in reversed(hist[-10:]):
                t = e.get("time")
                try:
                    if not isinstance(t, (int, float)) or isinstance(t, bool):
                        raise ValueError("no time")
                    when = time.strftime("%d.%m %H:%M", time.localtime(float(t)))
                except (TypeError, ValueError, OSError, OverflowError):
                    when = "?"
                label = str(e.get("label") or "?")[:80]
                combo.addItem(f"{when} · {enginemod.title(e.get('engine'))} · {label}", e)
            combo.setEnabled(True)
            combo.setCurrentIndex(0)
        combo.blockSignals(False)
        self._show_history()

    def _show_history(self):
        """Подробности выбранного подбора: полная проверка, причины выбора и отказов."""
        combo, detail = getattr(self, "hist_combo", None), getattr(self, "hist_detail", None)
        if combo is None or detail is None:
            return
        e = combo.currentData()
        if not isinstance(e, dict):
            detail.setText("После первого подбора здесь появится объяснение, почему выбрана стратегия.")
            return
        lines = [f"Почему: {e.get('why', '—')}"]
        rows = [r for r in (e.get("candidates") or []) if isinstance(r, dict)]
        if rows:
            lines.append("Полная проверка: " + "; ".join(
                f"{r.get('label', r.get('name', '?'))} — {r.get('bypass', '?')} из {r.get('bypass_total', '?')}"
                for r in rows))
        tg = e.get("telegram") or {}
        if tg.get("needs_vpn"):
            lines.append("Telegram требует VPN: его серверы блокируются по IP, обход тут не помогает.")
        rejected = [r for r in (e.get("rejected") or []) if isinstance(r, dict)]
        if rejected:
            shown = "; ".join(f"{r.get('name', '?')} — {r.get('why', '?')}" for r in rejected[:8])
            more = f" и ещё {len(rejected) - 8}" if len(rejected) > 8 else ""
            lines.append("Отказы: " + shown + more)
        detail.setText("\n".join(lines))

    def _page_lists(self) -> QWidget:
        page, lay = self._page()
        self._header(lay, "Списки", "Ваши списки сайтов и адресов. Обход перечитывает их сам после сохранения.")
        self.list_combo = fit_combo(QComboBox())
        names = {"list-general-user.txt": "Сайты, для которых включить обход",
                 "list-exclude-user.txt": "Сайты, которые обход не трогает",
                 "ipset-exclude-user.txt": "IP-адреса, которые обход не трогает",
                 "games_manual": "Адреса игровых серверов (вручную)"}
        for key in lists.user_list_paths():
            self.list_combo.addItem(str(names.get(key, key)), key)
        self.list_combo.addItem("Программы, которые обход не трогает (exe)", "apps_exclude")  # a setting, not a file
        self.list_combo.currentIndexChanged.connect(self.load_list)
        lay.addWidget(self.list_combo)
        hint = q(QLabel(), objectName="muted", wordWrap=True)
        hint.setText("По одному домену или адресу в строке, строки с # - комментарии.")
        lay.addWidget(hint)
        self.lbl_list_count = q(QLabel(), objectName="muted")
        lay.addWidget(self.lbl_list_count)
        self.list_edit = q(QPlainTextEdit(), objectName="editor")
        lay.addWidget(self.list_edit, 1)  # редактор забирает всю высоту: без этого пустота расползалась между строками
        r = QHBoxLayout()
        r.setSpacing(8)
        b = q(QPushButton("Сохранить"), objectName="primary")
        b.setMinimumWidth(140)
        b.clicked.connect(self.save_list)
        b_open = q(QPushButton("Открыть папку списков"), objectName="text")
        b_open.setToolTip("Открыть папку с файлами списков в проводнике")
        b_open.clicked.connect(self.open_lists)
        r.addWidget(b)
        r.addStretch()
        r.addWidget(b_open)
        lay.addLayout(r)
        return page

    def open_lists(self):
        """Open the lists folder. It may not exist yet on a fresh or trimmed install: create it before startfile."""
        paths.LISTS.mkdir(parents=True, exist_ok=True)
        os.startfile(str(paths.LISTS))

    def _title_bar(self):
        """Dark or light window title bar to match the theme."""
        try:
            import ctypes
            hwnd, on = int(self.winId()), ctypes.c_int(0 if self._light else 1)
            for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new / pre-20H1 builds)
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), 4) == 0:
                    break
        except Exception:  # noqa: BLE001
            pass

    def apply_theme(self, force: bool = False):
        """Follow the Windows light/dark setting (checked at start and every ~10 s)."""
        light = style.windows_light()
        if style.set_theme(light) or force:
            self._light = light
            app = QApplication.instance()
            if isinstance(app, QApplication):
                app.setStyleSheet(style.build_style())
            self._title_bar()
            self.update()
            for w in self.findChildren(QWidget):
                w.update()  # custom-painted widgets read the tokens on paint
            if hasattr(self, "diag_table"):  # colors baked into items / rich text: refill them
                if getattr(self, "_last_diag", None):
                    self.on_diag_done(self._last_diag)
                self.fill_games()
                self.fill_stats()

    def _engine_version_text(self) -> str:
        """Active engine title plus its version when the title does not already include it."""
        title = enginemod.title(self.engine)
        try:
            ver = enginemod.version(self.engine)
        except Exception:  # noqa: BLE001 (a trimmed build has no updater: the header still shows)
            return title
        if not ver or ver in title:
            return title
        return f"{title}, версия {ver}"

    def _update_version_label(self):
        """«ZapretAuto 2.7.0 · Flowseal 2.0.0», not the bundled 1.10.4: the header must match the active engine."""
        from app import __version__
        self.lbl_ver.setText(f"ZapretAuto {__version__} · {self._engine_version_text()}")

    def set_chips(self, res: dict):
        """Service status chips after an access check: a dot and the name, and the words when it fails."""
        while self.chips.count():
            it = self.chips.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.hide()  # deleteLater waits for the event loop: the old chip showed under the new
                w.deleteLater()
        res = dict(res)
        speed = res.pop("Скорость YouTube", None)  # one YouTube chip: "медленно" when it opens but crawls
        for name, ok in res.items():
            slow = name == "YouTube" and ok and speed is False
            self.chips.addWidget(StatusChip(name, ok and not slow, "медленно" if slow else ""))
        self.chips.invalidate()

    def set_advanced(self, on: bool, save: bool = True):
        """Show/hide expert settings. Вкладка «Списки» видна всегда: это не экспертная настройка."""
        self.adv_box.setVisible(on)
        self.btn_adv.setText("Дополнительно ▾" if on else "Дополнительно ▸")
        if save:
            self.save(show_advanced=on)

    def fill_stats(self):
        s = stats.summary(7)
        last = time.strftime("%d.%m %H:%M", time.localtime(s["last_repick"])) if s["last_repick"] else "не было"
        pct = f"{s['ok_pct']}%" if s["ok_pct"] is not None else "ещё нет данных"
        rows = [("Обход работал", f"{s['uptime_h']} ч"),
                ("Фоновых проверок", f"{s['checks']}, успешных {pct}" if s["checks"] else "ещё не было"),
                ("Сам чинил обход", f"{s['repicks']} раз, последний: {last}"),
                ("Неожиданных остановок обхода", str(s["crashes"])),
                ("Обновлений IP-списка", str(s["ipset"]))]
        if s["switches"]:
            for t, n in s["switches"][-3:]:  # одна строка на смену: длинная строка рвалась на три
                rows.append(("Смена стратегии", f"{time.strftime('%d.%m %H:%M', time.localtime(t))} · {n}"))
        muted = style.C["on_surface_variant"]
        self.lbl_stats.setText(
            f"<div style='font-weight:600; margin-bottom:6px'>За последние {s['days']} дней</div>"
            "<table cellspacing='0' cellpadding='3'>"
            + "".join(f"<tr><td style='color:{muted}; padding-right:18px'>{html.escape(str(k))}</td>"
                      f"<td style='text-align:right'>{html.escape(str(v))}</td></tr>" for k, v in rows)
            + "</table>")

    def show_strategy_help(self):
        """«?» у стратегии: та же подсказка, что при наведении, но по нажатию и без окна."""
        pos = self.btn_desc_help.mapToGlobal(QPoint(0, self.btn_desc_help.height() + 2))
        QToolTip.hideText()
        QToolTip.showText(pos, self.describe_full(), self.btn_desc_help)

    def describe(self) -> str:
        """Коротко: «комбинация ALT8+FTAA+ALT11». Полные имена и группы - в describe_full()."""
        c = self.settings.get("strategy")
        if not c:
            return "не выбрана"
        if c.get("picks"):
            names = dict.fromkeys([c["base"], *c["picks"].values()])
            return "комбинация " + "+".join(short_name(n) for n in names)
        return c["base"]

    def describe_full(self) -> str:
        """Полные имена и группы для подсказки: «комбинация ALT8 + FAKE TLS AUTO ALT (Google)»."""
        c = self.settings.get("strategy") or {}
        if not c.get("picks"):
            return self.describe()
        by_name: dict[str, list[str]] = {}
        for g, n in c["picks"].items():
            by_name.setdefault(n, []).append(group_name(g))
        parts = [c["base"]] + [f"{n} ({', '.join(gs)})" for n, gs in by_name.items() if n != c["base"]]
        return "комбинация " + " + ".join(parts)

    def refresh(self):
        run = self.runner.running
        state = "busy" if self.busy else ("on" if run else "off")
        if getattr(self, "_icon_state", None) != state:  # redraw only on change
            self._icon_state = state
            self.tray.setIcon(app_icon(COLORS[state]))
            self.setWindowIcon(app_icon(COLORS[state]))
        self.progress.setVisible(self.busy)
        self.btn_cancel.setVisible(self.busy and self._cancellable)
        if not self.busy:
            self.progress.setRange(0, 0)
        title = self.busy_text if self.busy else ("Обход включён" if run else "Обход выключен")
        if self.status.text() != title:
            self.status.setText(title)
        desc = self.describe()  # once per tick: it builds strings and reads the saved strategy
        full = self.describe_full()  # tooltip: abbreviations in the status line, full names on hover
        if getattr(self, "_desc_tip", None) != full:
            self._desc_tip = full
            self.substatus.setToolTip(full)
            self.btn_desc_help.setToolTip(full)
        # «?» нужен, только когда подсказка добавляет что-то к строке статуса
        want_help = not self.busy and not self.error and full != desc
        if self.btn_desc_help.isHidden() == want_help:
            self.btn_desc_help.setVisible(want_help)
        sub = ""
        if self.error and not self.busy:
            sub = self.error
        elif not self.busy:
            note = getattr(self, "_check_note", "")
            if note:
                sub = note
            else:
                # две строки в выключенном состоянии: «?» встаёт в конце строки со стратегией, а не у края окна
                sub = f"Стратегия: {desc}" if run else "Нажмите кнопку, чтобы включить.\nСтратегия: " + desc
        if sub and self.substatus.text() != sub:
            self.substatus.setText(sub)
        err = "yes" if self.error and not self.busy else "no"
        if self.substatus.property("error") != err:
            self.substatus.setProperty("error", err)
            self.substatus.style().unpolish(self.substatus)
            self.substatus.style().polish(self.substatus)
        last = getattr(self, "_last_check", None)
        tip = f"ZapretAuto, {title}\n{desc}"
        if last:
            ok = "всё работает" if last[1] else "есть сбои"
            tip += f"\nпроверка {time.strftime('%H:%M', time.localtime(last[0]))}: {ok}"
        if getattr(self, "_tray_tip", None) != tip:
            self._tray_tip = tip
            self.tray.setToolTip(tip[:127])  # Windows truncates tray tooltips at 127 chars
        self.btn_toggle.setAccessibleName(title)
        locked = self.busy or self._diag_running or self._fix_busy  # проверка или исправление: обход не трогаем
        for w in (self.btn_toggle, self.combo, self.box_settings, self.btn_check_access, self.btn_site):
            w.setEnabled(not locked)
        self.btn_toggle.set_state(state)
        self.act_toggle.setText("Выключить" if run else "Включить")
        self.btn_auto.setEnabled(not locked)
        self.btn_mix.setEnabled(not locked and self.engine != enginemod.FLOWSEAL2)
        c = self.settings.get("strategy")
        manual = c and not c.get("picks") and c != self._auto_choice()
        idx = max(0, self.combo.findText(c["base"])) if manual and c else 0
        if self.combo.currentIndex() != idx:
            self.combo.setCurrentIndex(idx)
        self._sync_diag_controls()  # во время подбора или исправления кнопки диагностики не нажимаются

    def fill_games(self):
        games = self.watcher.games() if self.watcher else {}
        ign = {x.lower() for x in self.settings.get("games_ignore", [])}
        excl = {x.lower() for x in self.settings.get("games_exclude", [])}
        capture = bool(self.settings.get("game_capture", True))
        groups: dict[str, dict] = {}
        for exe, g in games.items():
            if exe in ign:
                continue
            name = gamewatch.display_name(exe, g.get("path"))
            row = groups.setdefault(name, {"name": name, "exes": [], "ips": 0, "ping": None, "active": False,
                                           "manual": False})
            row["exes"].append(exe)
            row["ips"] += len(g.get("ips") or ())
            row["manual"] = row["manual"] or bool(g.get("manual"))
            ping = g.get("ping_ms")
            if ping is not None and (row["ping"] is None or ping < row["ping"]):
                row["ping"] = ping
            row["active"] = row["active"] or bool(g.get("active"))
        rows = [r for r in groups.values() if r["ips"] or r["active"] or r["manual"]]
        for r in rows:  # вне обхода, только если исключены все процессы этой игры
            r["out"] = not capture or all(e in excl for e in r["exes"])
        self.games_empty.setVisible(not rows)
        self.games_empty.setText(
            "Пока игр не найдено. Запустите игру, она появится здесь сама." if self.settings.get("game_watch", True)
            else "Включите «Следить за играми» в настройках, запущенные игры появятся здесь сами.")
        self.table.setVisible(bool(rows))
        self.table.blockSignals(True)  # a check state set while filling must not call back
        try:
            self._sync_games_table(rows, capture)
        finally:
            self.table.blockSignals(False)
        self._fill_home_games(rows)

    def _sync_games_table(self, rows: list[dict], capture: bool) -> None:
        """Update rows in place: a full rebuild every 2 s reset the selection and flickered."""
        keys = [r["name"] for r in rows]
        rebuild = getattr(self, "_games_keys", None) != keys
        if rebuild:
            cur = self.table.currentRow()
            item = self.table.item(cur, 0) if cur >= 0 else None
            cur_name = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            self._games_keys = keys
            self.table.setRowCount(len(rows))
            for i, r in enumerate(rows):
                name = QTableWidgetItem()
                name.setData(Qt.ItemDataRole.UserRole, r["exes"][0])
                name.setData(Qt.ItemDataRole.UserRole + 1, tuple(r["exes"]))
                name.setToolTip("\n".join(r["exes"]))
                self.table.setItem(i, 0, name)
                for j in (1, 2, 3):
                    self.table.setItem(i, j, QTableWidgetItem())
                self.table.setItem(i, 4, QTableWidgetItem())
            if cur_name in keys:
                self.table.setCurrentCell(keys.index(cur_name), 0)
        for i, r in enumerate(rows):
            status = "вне обхода" if r["out"] else ("играете" if r["active"] else "—")
            values = (r["name"], str(r["ips"]), "—" if r["ping"] is None else f"{r['ping']:.0f}", status)
            for j, text in enumerate(values):
                it = self.table.item(i, j)
                if it is None:
                    it = QTableWidgetItem()
                    self.table.setItem(i, j, it)
                if it.text() != text:
                    it.setText(text)
            self.table.item(i, 1).setData(Qt.ItemDataRole.EditRole, r["ips"])  # сортировка по числу
            box = self.table.item(i, 4)
            want = Qt.CheckState.Unchecked if r["out"] else Qt.CheckState.Checked
            if box.checkState() != want:
                box.setCheckState(want)
        if rebuild or getattr(self, "_games_capture", None) != capture:
            self._games_capture = capture
            tip = ("Перехват игр выключен в настройках" if not capture else
                   "Снимите галочку, серверы этой игры останутся вне обхода, игра останется в списке")
            flags = (Qt.ItemFlag.NoItemFlags if not capture else
                     (Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable))
            for i in range(len(rows)):
                box = self.table.item(i, 4)
                if box is not None:
                    box.setToolTip(tip)
                    box.setFlags(flags)

    def _fill_home_games(self, rows: list[dict]) -> None:
        """Home card: running games first, then the ones with most servers; three at most."""
        if not self.settings.get("game_watch", True):
            text = "Слежение за играми выключено, включите его в «Настройках»."
        elif not rows:
            text = "Пока игр не найдено. Запустите игру, она появится здесь сама."
        else:
            top = sorted(rows, key=lambda r: (not r["active"], -r["ips"]))[:3]
            lines = []
            for r in top:
                if r["out"]:
                    state = "вне обхода"
                elif r["active"]:
                    state = (f"<span style='color:{style.C["good"]}'>играете</span>"
                             + (f", {r['ping']:.0f} мс" if r["ping"] is not None else ""))
                else:
                    state = f"{r['ips']} адресов в обходе"
                lines.append(f"<span style='color:{style.C["on_surface"]}'>{html.escape(r['name'])}</span>, {state}")
            more = len(rows) - len(top)
            text = "<br>".join(lines) + (f"<br>и ещё {more}" if more > 0 else "")
        if self.lbl_games.text() != text:
            self.lbl_games.setText(text)

    def fill_isp(self):
        """«Провайдер: X»: только название, без общей базы стратегий."""
        if tester.vpn_active():
            self.lbl_isp.hide()
            return
        from app import sharedb

        def done(who):
            if not who:
                self.lbl_isp.hide()
                return
            asn, name = who
            self.lbl_isp.setText(f"Провайдер: {name or asn}")
            self.lbl_isp.show()

        self._run(lambda log: sharedb.isp(), done)

    def _pick_summary(self):
        """What the pick achieved, in one line (log + tray), and the service chips from its final runs."""
        lp = self.settings.get("last_pick") or {}
        if not lp.get("total") or time.time() - lp.get("time", 0) > 600:
            return
        if "bypass_total" in lp:
            line = (f"Готово: {self.describe()}, проходит {lp['bypass_score']} из {lp['bypass_total']} "
                    "обходимых")
            before = lp.get("before_bypass")
        else:
            line = f"Готово: {self.describe()}, проходит {lp['score']} из {lp['total']} проверок"
            before = lp.get("before")
        if before is not None:
            line += f" (было {before})"
        if lp.get("services"):
            self.set_chips(lp["services"])
            bad = [k for k, v in lp["services"].items()
                   if not v and k != "Скорость YouTube" and not k.startswith("Telegram")]
            if bad:
                line += ". Не открывается: " + ", ".join(bad)
        tg = lp.get("telegram") or {}
        if tg.get("needs_vpn"):
            line += ". Telegram требует VPN (обход по IP не помогает)"
        elif tg.get("checked") and tg.get("web") is False:
            line += ". Telegram (веб) не открывается"
        self.log(line)
        self.notify(line)
