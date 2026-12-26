"""Custom widgets of the Material 3 look: switch, navigation rail, pages, power button, setting rows."""
from typing import Any, TypeVar

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QRect, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .style import ICON_FONT, C, glyph

T = TypeVar("T")


def q(obj: T, **props: Any) -> T:
    """Создать виджет и сразу выставить свойства: `q(QLabel(), objectName="h2", wordWrap=True)`.

    PySide6 принимает их и в конструкторе, но в заглушках типов таких параметров нет, поэтому явные сеттеры
    дают и понятный код, и чистый pyright: свойство `objectName` → `setObjectName` и т. д."""
    for name, value in props.items():
        getattr(obj, "set" + name[0].upper() + name[1:])(value)
    return obj


class TextLine(QLabel):
    """Подпись, которая просит ровно свою ширину: соседний виджет встаёт за текстом, а не у края строки.

    Обычный QLabel с wordWrap просит произвольно узкую ширину: строка статуса ломалась на три строки.
    Длинный текст всё равно переносится: у QLabel остаётся heightForWidth."""
    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        # самая длинная строка (текст может быть заранее разбит на строки) + 2: ровно по метрикам Qt
        # считает перенос иначе и ломает строку пополам
        widest = max((self.fontMetrics().horizontalAdvance(line) for line in self.text().splitlines()), default=0)
        return QSize(widest + 2, hint.height())


def _alpha(color: str, a: float) -> QColor:
    c = QColor(color)
    c.setAlphaF(a)
    return c
class Switch(QAbstractButton):
    """M3 switch: 46×28 track; the handle grows and slides right when on. Behaves like a QCheckBox."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)  # repaint on enter/leave: the hover state layer is drawn by hand
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._pos = 0.0  # 0 = off, 1 = on (animated)
        self._anim = q(QVariantAnimation(self), duration=150, easingCurve=QEasingCurve(QEasingCurve.Type.OutCubic))
        self._anim.valueChanged.connect(self._set_pos)
        self.toggled.connect(self._animate)
    _kbd = False
    def focusInEvent(self, e) -> None:  # noqa: N802
        self._kbd = e.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        super().focusInEvent(e)
    def sizeHint(self) -> QSize:
        return QSize(56, 38)
    def _set_pos(self, v) -> None:
        self._pos = float(v)
        self.update()
    def _animate(self, on: bool) -> None:
        if not self.isVisible():  # set before shown (settings load): no motion, just the state
            self._set_pos(1.0 if on else 0.0)
            return
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()
    def setChecked(self, on: bool) -> None:  # noqa: N802 (Qt API)
        super().setChecked(on)
        if not self.isVisible():
            self._set_pos(1.0 if on else 0.0)
    def showEvent(self, e) -> None:  # noqa: N802
        self._set_pos(1.0 if self.isChecked() else 0.0)
        super().showEvent(e)
    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        en = self.isEnabled()
        t = self._pos
        track = QRectF(4, 5, 46, 28)
        on_track, off_track = QColor(C["primary"]), QColor(C["surface_highest"])
        mix = QColor.fromRgbF(off_track.redF() * (1 - t) + on_track.redF() * t,
                              off_track.greenF() * (1 - t) + on_track.greenF() * t,
                              off_track.blueF() * (1 - t) + on_track.blueF() * t)
        if not en:
            mix = _alpha(C["on_surface"], .12)
        p.setPen(QPen(QColor(C["outline"]) if en else _alpha(C["on_surface"], .12), 2) if t < .5 else Qt.PenStyle.NoPen)
        p.setBrush(mix)
        p.drawRoundedRect(track.adjusted(1, 1, -1, -1) if t < .5 else track, 14, 14)
        d = 14 + 7 * t + (3 if self.isDown() else 0)
        cx, cy = 18 + 18 * t, 19.0
        kbd = self.hasFocus() and self._kbd
        if (self.underMouse() or kbd) and en:  # state layer; focus shows only when it came from the keyboard
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_alpha(C["primary"] if t > .5 else C["on_surface"], .12 if kbd else .08))
            p.drawEllipse(QPointF(cx, cy), 18, 18)
        p.setPen(Qt.PenStyle.NoPen)
        handle = QColor(C["on_primary"]) if t > .5 else QColor(C["outline"])
        if not en:
            handle = _alpha(C["on_surface"], .38)
        p.setBrush(handle)
        p.drawEllipse(QPointF(cx, cy), d / 2, d / 2)
        if t > .5:  # check mark inside the handle: the state is readable without color
            p.setPen(QPen(QColor(C["on_primary_container"] if en else C["surface"]), 2, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            path = QPainterPath(QPointF(cx - 4.5, cy))
            path.lineTo(cx - 1.5, cy + 3)
            path.lineTo(cx + 4.5, cy - 3)
            p.drawPath(path)
        p.end()
    def hitButton(self, pos) -> bool:  # noqa: N802
        return self.rect().contains(pos)
class SettingRow(QWidget):
    """One line: title on the left, a switch on the right; the description shows on hover (row and switch).
    A click anywhere on the row flips the switch."""
    def __init__(self, title: str, text: str, switch: Switch, parent=None):
        super().__init__(parent)
        self.setObjectName("row")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(text)
        self.switch = switch
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 4, 0)
        lay.setSpacing(12)
        self.title = q(QLabel(title), objectName="rowTitle")
        lay.addWidget(self.title, 1)
        lay.addWidget(switch, 0, Qt.AlignmentFlag.AlignVCenter)
    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.switch.isEnabled() and self.rect().contains(e.position().toPoint()):
            self.switch.toggle()
        super().mouseReleaseEvent(e)
    def changeEvent(self, e) -> None:  # noqa: N802
        super().changeEvent(e)
        self.title.setEnabled(self.switch.isEnabled())
class InputRow(QWidget):
    """One line: title on the left, a short field on the right; the description shows on hover."""
    def __init__(self, title: str, text: str, edit, width: int = 190, parent=None):
        super().__init__(parent)
        self.setObjectName("row")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setToolTip(text)
        self.edit = edit
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 4, 8, 4)
        lay.setSpacing(12)
        label = q(QLabel(title), objectName="rowTitle")
        label.setBuddy(edit)  # скринридер и Alt+буква видят связь подписи с полем
        lay.addWidget(label, 1)
        edit.setToolTip(text)
        edit.setAccessibleName(title)
        edit.setAccessibleDescription(text)
        edit.setFixedWidth(width)
        lay.addWidget(edit, 0, Qt.AlignmentFlag.AlignVCenter)
def fit_combo(cb: QComboBox, rows: int = 12) -> QComboBox:
    """Длинный список не разворачивается на весь экран: не больше rows строк с прокруткой, ширина по
    содержимому, длинные имена обрезаются справа. Один вид для всех выпадающих списков в программе."""
    cb.setMaxVisibleItems(rows)
    cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    view = cb.view()
    if view is not None:
        view.setTextElideMode(Qt.TextElideMode.ElideRight)
    return cb


def fit_font(font: QFont, text: str, room: int) -> QFont:
    """Шрифт не крупнее исходного, при котором подпись влезает в room пикселей (минимум 8 px)."""
    f = QFont(font)
    while f.pixelSize() > 8 and QFontMetrics(f).horizontalAdvance(text) > room:
        f.setPixelSize(f.pixelSize() - 1)
    return f


class FlowLayout(QLayout):
    """Плашки переносятся на следующую строку, а не уезжают за край карточки.

    Число проверок не ограничено: своих адресов может быть сколько угодно, и в одну строку они не влезают.
    Раскладка спрашивает heightForWidth, поэтому родительский QVBoxLayout сам отводит нужную высоту."""
    def __init__(self, parent=None, spacing: int = 6):
        super().__init__(parent)
        self._items: list[Any] = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)
    def addItem(self, item) -> None:  # noqa: N802 (Qt API)
        self._items.append(item)
        self.invalidate()
    def count(self) -> int:
        return len(self._items)
    def itemAt(self, i: int):  # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None
    def takeAt(self, i: int):  # noqa: N802
        item = self._items.pop(i) if 0 <= i < len(self._items) else None
        self.invalidate()
        return item
    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True
    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        # по умолчанию layout просит всё свободное место и пустая строка плашек съедала высоту страницы
        return Qt.Orientation(0)
    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._lay_out(QRect(0, 0, width, 0), test=True)
    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._lay_out(rect, test=False)
    def sizeHint(self) -> QSize:
        return self.minimumSize()
    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for it in self._items:
            size = size.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())
    def _lay_out(self, rect: QRect, test: bool) -> int:
        m = self.contentsMargins()
        x0 = rect.x() + m.left()
        y = rect.y() + m.top()
        x = x0
        right = rect.x() + rect.width() - m.right()
        row = 0
        for it in self._items:
            hint = it.sizeHint()
            if row and x + hint.width() > right:  # не влезло в строку: начинаем следующую
                x = x0
                y += row + self.spacing()
                row = 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self.spacing()
            row = max(row, hint.height())
        return y + row - rect.y() + m.bottom()


class RailButton(QAbstractButton):
    """Navigation rail destination: icon in a pill-shaped active indicator, label below."""
    def __init__(self, icon: str, text: str, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setText(text)
        self._icon = icon
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Ctrl+1..6 switch pages; a focus pill on start looked like a 2nd selection
        self.setFixedSize(96, 54)
        self.setToolTip(text)
    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        pill = QRectF((self.width() - 48) / 2, 4, 48, 28)
        if on or self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C["secondary_container"]) if on else _alpha(C["on_surface"], .08))
            p.drawRoundedRect(pill, 14, 14)
        f = QFont(ICON_FONT)
        f.setPixelSize(16)
        p.setFont(f)
        p.setPen(QColor(C["on_secondary_container"] if on else C["on_surface_variant"]))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, glyph(self._icon))
        f = QFont(self.font())
        f.setPixelSize(11)
        f.setWeight(QFont.Weight.DemiBold if on else QFont.Weight.Medium)
        p.setFont(f)
        p.setPen(QColor(C["on_surface"] if on else C["on_surface_variant"]))
        # «Диагностика» шире кнопки: уменьшаем шрифт, а если и это не помогло - многоточие, иначе текст
        # вылезал за край рейла
        room = self.width() - 6
        f = fit_font(f, self.text(), room)
        p.setFont(f)
        fm = QFontMetrics(f)
        label = fm.elidedText(self.text(), Qt.TextElideMode.ElideRight, room)
        p.drawText(QRectF(0, 34, self.width(), 16), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, label)
        p.end()
class Rail(QWidget):
    """Vertical navigation rail; emits the index of the chosen destination."""
    changed = Signal(int)
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("rail")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(104)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(4, 10, 4, 10)
        self._lay.setSpacing(4)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idClicked.connect(self.changed.emit)
        self._lay.addStretch(1)
        self.buttons: list[RailButton] = []
    def add(self, icon: str, text: str) -> RailButton:
        b = RailButton(icon, text)
        self._group.addButton(b, len(self.buttons))
        self._lay.insertWidget(self._lay.count() - 1, b, 0, Qt.AlignmentFlag.AlignHCenter)
        self.buttons.append(b)
        if len(self.buttons) == 1:
            b.setChecked(True)
        return b
    def select(self, i: int) -> None:
        if 0 <= i < len(self.buttons):
            self.buttons[i].setChecked(True)
class Pages(QStackedWidget):
    """A stack of pages driven by a Rail, with the QTabWidget calls the window and tests use."""
    def __init__(self, rail: Rail, parent=None):
        super().__init__(parent)
        self.rail = rail
        rail.changed.connect(self.setCurrentIndex)
        self.currentChanged.connect(rail.select)
    def addTab(self, w: QWidget, text: str, icon: str = "home") -> int:  # noqa: N802
        self.rail.add(icon, text)
        return self.addWidget(w)
    def setTabVisible(self, i: int, on: bool) -> None:  # noqa: N802
        self.rail.buttons[i].setVisible(on)
        if not on and self.currentIndex() == i:
            self.setCurrentIndex(0)
S = 88  # power button size, px
class PowerButton(QAbstractButton):
    """The one bold element: a big round toggle whose ring tells the state (off / on / working)."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.state = "off"
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedSize(S, S)
        self._spin = 0.0
        self._anim = q(QVariantAnimation(self, startValue=0.0, endValue=360.0, duration=1400), loopCount=-1)
        self._anim.valueChanged.connect(self._rot)
    _kbd = False
    def focusInEvent(self, e) -> None:  # noqa: N802
        self._kbd = e.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        super().focusInEvent(e)
    def _rot(self, v) -> None:
        self._spin = float(v)
        self.update()
    def set_state(self, state: str) -> None:
        if state == self.state:
            return
        self.state = state
        if state == "busy":
            self._anim.start()
        else:
            self._anim.stop()
        self.update()
    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ring = {"on": C["good"], "busy": C["warn"]}.get(self.state, C["outline_variant"])
        fill = {"on": C["good_container"], "busy": C["warn_container"]}.get(self.state, C["surface_high"])
        fg = {"on": C["good"], "busy": C["warn"]}.get(self.state, C["on_surface_variant"])
        r = QRectF(4, 4, S - 8, S - 8)
        if self.underMouse() and self.isEnabled():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_alpha(fg, .10))
            p.drawEllipse(QRectF(0, 0, S, S))
        # busy: a dim ring, so the bright moving arc on it is visible (same color before: no motion was seen)
        p.setPen(QPen(_alpha(ring, .3) if self.state == "busy" else QColor(ring), 3))
        p.setBrush(QColor(fill))
        p.drawEllipse(r)
        if self.state == "busy":  # a moving arc: work in progress
            p.setPen(QPen(QColor(C["warn"]), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(r, int(-self._spin * 16), 90 * 16)
        if self.hasFocus() and self._kbd:  # ring only for keyboard focus, not on start / after a click
            p.setPen(QPen(QColor(C["primary"]), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(1, 1, S - 2, S - 2))
        pen = QPen(QColor(fg), 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        cx, cy, rr = S / 2, S / 2 + 2, S * .17
        p.drawArc(QRectF(cx - rr, cy - rr, 2 * rr, 2 * rr), 125 * 16, 290 * 16)
        p.drawLine(QPointF(cx, cy - rr - 5), QPointF(cx, cy - 4))
        p.end()
class StatusChip(QWidget):
    """Service status: a colored dot and the name; the text says the state, the dot repeats it."""
    def __init__(self, name: str, ok: bool | None, note: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("chip")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)  # never squeezed into a clipped label
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setProperty("ok", "none" if ok is None else ("yes" if ok else "no"))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 12, 4)
        lay.setSpacing(8)
        self.dot = q(QLabel(), objectName="dot")
        self.dot.setFixedSize(8, 8)
        self.dot.setProperty("ok", self.property("ok"))
        note = note or ("" if ok is None or ok else "нет")  # short: the chips share one row
        lab = q(QLabel(name + (f": {note}" if note else "")), objectName="chipText")
        lab.setProperty("ok", self.property("ok"))
        lay.addWidget(self.dot)
        lay.addWidget(lab)
        self.setToolTip(f"{name}: " + ("не проверено" if ok is None else
                                       ("работает" if ok else ("медленно" if note == "медленно" else "не открывается"))))
