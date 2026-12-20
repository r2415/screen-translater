import inspect
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from morph.tokenizer import Morpheme
from review.store import Saved, VocabStore


def _install_qt_stubs_if_needed():
    if sys.modules.get("PySide6") is not None:
        return
    if "PySide6" not in sys.modules:
        try:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PySide6.QtWidgets import QApplication

            if QApplication.instance() is None:
                _install_qt_stubs_if_needed._app = QApplication([])
            return
        except ImportError:
            pass

    qt_mod = types.ModuleType("PySide6")
    qt_core = types.ModuleType("PySide6.QtCore")
    qt_gui = types.ModuleType("PySide6.QtGui")
    qt_widgets = types.ModuleType("PySide6.QtWidgets")

    class _SignalInstance:
        def __init__(self, pass_checked: bool = False):
            self._slots = []
            self._pass_checked = pass_checked

        def connect(self, slot):
            self._slots.append(slot)

        def disconnect(self, slot=None):
            if slot is None:
                self._slots.clear()
            elif slot in self._slots:
                self._slots.remove(slot)

        def emit(self, *args):
            for slot in list(self._slots):
                if self._pass_checked and not args:
                    # Emulate libpyside QAbstractButton.clicked(bool checked = false):
                    # 0-arg Python functions/methods get (), partial or >=1-arg callables get (False,)
                    if hasattr(slot, "__code__"):
                        bound = 1 if getattr(slot, "__self__", None) is not None else 0
                        argcount = slot.__code__.co_argcount - bound
                        has_varargs = bool(slot.__code__.co_flags & inspect.CO_VARARGS)
                        if argcount == 0 and not has_varargs:
                            slot()
                            continue
                    slot(False)
                else:
                    slot(*args)

    class Signal:
        def __init__(self, *_types):
            self._name = ""

        def __set_name__(self, owner, name):
            self._name = f"_sig_{name}"

        def __get__(self, instance, owner=None):
            if instance is None:
                return self
            sig = getattr(instance, self._name, None)
            if sig is None:
                sig = _SignalInstance()
                setattr(instance, self._name, sig)
            return sig

    class QObject:
        def __init__(self, *args, **kwargs):
            pass

    class QPoint:
        def __init__(self, x=0, y=0):
            self._x = x
            self._y = y

        def x(self):
            return self._x

        def y(self):
            return self._y

        def toPoint(self):
            return self

        def __add__(self, other):
            return QPoint(self._x + other.x(), self._y + other.y())

        def __sub__(self, other):
            return QPoint(self._x - other.x(), self._y - other.y())

        def __eq__(self, other):
            return isinstance(other, QPoint) and self._x == other.x() and self._y == other.y()

        def __repr__(self):
            return f"QPoint({self._x}, {self._y})"

    class QSize:
        def __init__(self, w=0, h=0):
            self._w = w
            self._h = h

        def width(self):
            return self._w

        def height(self):
            return self._h

        def expandedTo(self, other):
            return QSize(max(self._w, other.width()), max(self._h, other.height()))

        def __iadd__(self, other):
            self._w += other.width()
            self._h += other.height()
            return self

        def __eq__(self, other):
            return isinstance(other, QSize) and self._w == other.width() and self._h == other.height()

        def __repr__(self):
            return f"QSize({self._w}, {self._h})"

    class QRect:
        def __init__(self, *args):
            if len(args) == 4:
                self._x, self._y, self._w, self._h = args
            elif len(args) == 2 and isinstance(args[0], QPoint) and isinstance(args[1], QSize):
                self._x, self._y = args[0].x(), args[0].y()
                self._w, self._h = args[1].width(), args[1].height()
            elif len(args) == 1 and isinstance(args[0], QRect):
                r = args[0]
                self._x, self._y, self._w, self._h = r.x(), r.y(), r.width(), r.height()
            else:
                self._x = self._y = self._w = self._h = 0

        def x(self):
            return self._x

        def y(self):
            return self._y

        def width(self):
            return self._w

        def height(self):
            return self._h

        def left(self):
            return self._x

        def top(self):
            return self._y

        def right(self):
            return self._x + self._w

        def bottom(self):
            return self._y + self._h

        def center(self):
            return QPoint(self._x + self._w // 2, self._y + self._h // 2)

        def topLeft(self):
            return QPoint(self._x, self._y)

        def bottomRight(self):
            return QPoint(self._x + self._w, self._y + self._h)

        def size(self):
            return QSize(self._w, self._h)

        def setLeft(self, v):
            old_right = self._x + self._w
            self._x = int(v)
            self._w = max(0, old_right - self._x)

        def setRight(self, v):
            self._w = max(0, int(v) - self._x)

        def setTop(self, v):
            old_bottom = self._y + self._h
            self._y = int(v)
            self._h = max(0, old_bottom - self._y)

        def setBottom(self, v):
            self._h = max(0, int(v) - self._y)

        def adjusted(self, dx1, dy1, dx2, dy2):
            return QRect(self._x + dx1, self._y + dy1, self._w + dx2 - dx1, self._h + dy2 - dy1)

        def intersected(self, other):
            x1 = max(self._x, other.x())
            y1 = max(self._y, other.y())
            x2 = min(self._x + self._w, other.x() + other.width())
            y2 = min(self._y + self._h, other.y() + other.height())
            return QRect(x1, y1, max(0, x2 - x1), max(0, y2 - y1))

        def __eq__(self, other):
            return (
                isinstance(other, QRect)
                and self._x == other._x
                and self._y == other._y
                and self._w == other._w
                and self._h == other._h
            )

    class Qt:
        class WindowType:
            FramelessWindowHint = 1
            WindowStaysOnTopHint = 2
            Tool = 4

        class WidgetAttribute:
            WA_TranslucentBackground = 1
            WA_Hover = 2
            WA_TransparentForMouseEvents = 3

        class FocusPolicy:
            StrongFocus = 1
            NoFocus = 0

        class TextInteractionFlag:
            TextSelectableByMouse = 1

        class CursorShape:
            ArrowCursor = 0
            PointingHandCursor = 1
            CrossCursor = 2
            SizeVerCursor = 3
            SizeHorCursor = 4
            SizeBDiagCursor = 5
            SizeFDiagCursor = 6
            OpenHandCursor = 7
            ClosedHandCursor = 8
            SizeAllCursor = 9

        class ScrollBarPolicy:
            ScrollBarAsNeeded = 0
            ScrollBarAlwaysOff = 1

        class TextFormat:
            RichText = 1
            PlainText = 0

        class AlignmentFlag:
            AlignCenter = 1
            AlignTop = 2

        class Orientation:
            def __init__(self, v=0):
                pass

        class MouseButton:
            LeftButton = 1
            RightButton = 2

        class Key:
            Key_Escape = 27
            Key_1 = 49
            Key_2 = 50
            Key_3 = 51
            Key_9 = 57
            Key_Left = 37
            Key_Right = 39
            Key_C = 67
            Key_F = 70
            Key_M = 77
            Key_P = 80
            Key_S = 83
            Key_T = 84
            Key_R = 82
            Key_W = 87
            Key_BracketLeft = 91
            Key_BracketRight = 93
            Key_Return = 13
            Key_Enter = 14
            Key_Space = 32

        class KeyboardModifier:
            ShiftModifier = 0x02000000

        class ItemDataRole:
            UserRole = 32

        class ItemFlag:
            ItemIsEditable = 2

    class _Style:
        def unpolish(self, _w):
            pass

        def polish(self, _w):
            pass

    class _Margins:
        def left(self):
            return 0

        def top(self):
            return 0

        def right(self):
            return 0

        def bottom(self):
            return 0

    class QWidget(QObject):
        def __init__(self, parent=None):
            super().__init__()
            self._visible = False
            self._enabled = True
            self._props = {}
            self._style = _Style()
            self._layout = MagicMock()
            self._pos = QPoint(0, 0)
            self._w = 500
            self._h = 200
            self._min_w = 0
            self._min_h = 0
            self._max_w = 16777215
            self._max_h = 16777215
            self._window_title = ""
            self._focus_policy = None
            self._explicitly_hidden = False

        def setWindowFlags(self, _f):
            pass

        def setAttribute(self, _a, _on=True):
            pass

        def setFocusPolicy(self, p):
            self._focus_policy = p

        def focusPolicy(self):
            return self._focus_policy

        def setObjectName(self, _n):
            pass

        def setStyleSheet(self, _s):
            pass

        def setCursor(self, _c):
            pass

        def unsetCursor(self):
            pass

        def setMouseTracking(self, _b):
            pass

        def setSizePolicy(self, *_a):
            pass

        def setToolTip(self, _t):
            pass

        def ensurePolished(self):
            pass

        def installEventFilter(self, _f):
            pass

        def setProperty(self, k, v):
            self._props[k] = v

        def property(self, k):
            return self._props.get(k)

        def style(self):
            return self._style

        def show(self):
            self._explicitly_hidden = False
            self._visible = True
            self.showEvent(None)

        def showEvent(self, _e):
            pass

        def hide(self):
            self._explicitly_hidden = True
            self._visible = False
            self.hideEvent(None)

        def hideEvent(self, _e):
            pass

        def close(self):
            self._explicitly_hidden = True
            self._visible = False
            self.closeEvent(None)

        def closeEvent(self, _e):
            pass

        def isVisible(self):
            return self._visible

        def isHidden(self):
            return not self._visible

        def setVisible(self, v):
            self._explicitly_hidden = not bool(v)
            self._visible = bool(v)

        def setEnabled(self, v):
            self._enabled = bool(v)

        def isEnabled(self):
            return self._enabled

        def raise_(self):
            pass

        def activateWindow(self):
            pass

        def setFocus(self):
            pass

        def grabKeyboard(self):
            pass

        def releaseKeyboard(self):
            pass

        def setParent(self, _p):
            pass

        def deleteLater(self):
            pass

        def layout(self):
            return self._layout

        def adjustSize(self):
            pass

        def setFixedWidth(self, w):
            self._w = int(w)
            self._min_w = int(w)
            self._max_w = int(w)

        def setFixedHeight(self, h):
            self._h = int(h)
            self._min_h = int(h)
            self._max_h = int(h)

        def setFixedSize(self, w, h):
            self.setFixedWidth(w)
            self.setFixedHeight(h)

        def setMinimumSize(self, w, h):
            self._min_w = int(w)
            self._min_h = int(h)

        def setMaximumSize(self, w, h):
            self._max_w = int(w)
            self._max_h = int(h)

        def setMinimumWidth(self, w):
            self._min_w = int(w)

        def setMaximumWidth(self, w):
            self._max_w = int(w)

        def setMinimumHeight(self, h):
            self._min_h = int(h)

        def setMaximumHeight(self, h):
            self._max_h = int(h)

        def minimumWidth(self):
            return self._min_w

        def maximumWidth(self):
            return self._max_w

        def minimumHeight(self):
            return self._min_h

        def maximumHeight(self):
            return self._max_h

        def width(self):
            return self._w

        def height(self):
            return self._h

        def sizeHint(self):
            return QSize(self._w, self._h)

        def hasHeightForWidth(self):
            return False

        def heightForWidth(self, _w):
            return self._h

        def geometry(self):
            return QRect(self._pos.x(), self._pos.y(), self._w, self._h)

        def frameGeometry(self):
            return self.geometry()

        def setGeometry(self, *args):
            if len(args) == 4:
                self._pos = QPoint(args[0], args[1])
                self._w, self._h = int(args[2]), int(args[3])
            elif len(args) == 1 and isinstance(args[0], QRect):
                r = args[0]
                self._pos = QPoint(r.x(), r.y())
                self._w, self._h = int(r.width()), int(r.height())

        def move(self, *args):
            if len(args) == 2:
                self._pos = QPoint(args[0], args[1])
            elif len(args) == 1:
                self._pos = args[0]

        def pos(self):
            return self._pos

        def x(self):
            return self._pos.x()

        def y(self):
            return self._pos.y()

        def size(self):
            return QSize(self._w, self._h)

        def font(self):
            return QFont()

        def setWindowTitle(self, t):
            self._window_title = str(t)

        def windowTitle(self):
            return self._window_title

        def resize(self, w, h):
            self._w = max(self._min_w, min(int(w), self._max_w))
            self._h = max(self._min_h, min(int(h), self._max_h))

    class QFrame(QWidget):
        class Shape:
            NoFrame = 0
            StyledPanel = 1

        def setFrameShape(self, _s):
            pass

    class QLabel(QWidget):
        def __init__(self, text="", parent=None):
            super().__init__(parent)
            self._text = str(text)

        def setText(self, t):
            self._text = str(t)

        def text(self):
            return self._text

        def clear(self):
            self._text = ""

        def setWordWrap(self, _w):
            pass

        def setTextInteractionFlags(self, _f):
            pass

        def setTextFormat(self, _f):
            self._text_format = _f

        def textFormat(self):
            return getattr(self, "_text_format", None)

        def setAlignment(self, _a):
            pass

    class QPushButton(QWidget):
        def __init__(self, text="", parent=None):
            super().__init__(parent)
            self._text = str(text)
            self._checkable = False
            self._checked = False
            self.clicked = _SignalInstance(pass_checked=True)
            self.toggled = _SignalInstance(pass_checked=True)

        def setText(self, t):
            self._text = str(t)

        def text(self):
            return self._text

        def setCheckable(self, c):
            self._checkable = bool(c)

        def isChecked(self):
            return self._checked

        def setChecked(self, c):
            self._checked = bool(c)
            self.toggled.emit(self._checked)

        def clicked_noop(self):
            pass

        def click(self):
            self.clicked.emit()

        def setFlat(self, _f):
            pass

    class QLineEdit(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._text = ""
            self.textChanged = _SignalInstance()

        def setPlaceholderText(self, _t):
            pass

        def text(self):
            return self._text

        def setText(self, t):
            self._text = str(t)
            self.textChanged.emit(self._text)

    class QLayout(QObject):
        def __init__(self, parent=None):
            super().__init__()
            self._margins = _Margins()

        def setContentsMargins(self, *_a):
            pass

        def contentsMargins(self):
            return self._margins

        def setSpacing(self, _s):
            pass

        def addWidget(self, w, *_a):
            if hasattr(w, "_explicitly_hidden") and not w._explicitly_hidden:
                w._visible = True
            item = MagicMock()
            item.widget.return_value = w
            item.sizeHint.return_value = QSize(80, 40)
            item.minimumSize.return_value = QSize(40, 20)
            if hasattr(self, "addItem"):
                self.addItem(item)

        def insertWidget(self, _idx, w, *_a):
            self.addWidget(w)

        def addLayout(self, _l):
            pass

        def addStretch(self, *_a):
            pass

        def removeWidget(self, _w):
            pass

        def setAlignment(self, _a):
            pass

        def setGeometry(self, _r):
            pass

        def activate(self):
            return True

        def hasHeightForWidth(self):
            return False

        def heightForWidth(self, _w):
            return 0

    class QVBoxLayout(QLayout):
        pass

    class QHBoxLayout(QLayout):
        pass

    class QSizePolicy:
        class Policy:
            Expanding = 1
            Preferred = 2

    class QAbstractItemView:
        class EditTrigger:
            DoubleClicked = 1
            EditKeyPressed = 2
            NoEditTriggers = 0

        class SelectionBehavior:
            SelectRows = 1

    class QHeaderView:
        class ResizeMode:
            Stretch = 1

    class QTableWidgetItem:
        def __init__(self, text=""):
            self._text = str(text)
            self._data = {}
            self._flags = Qt.ItemFlag.ItemIsEditable
            self._col = 0

        def setData(self, role, val):
            self._data[role] = val

        def data(self, role):
            return self._data.get(role)

        def setToolTip(self, _t):
            pass

        def flags(self):
            return self._flags

        def setFlags(self, f):
            self._flags = f

        def text(self):
            return self._text

        def column(self):
            return self._col

    class QTableWidget(QWidget):
        def __init__(self, rows=0, cols=0, parent=None):
            super().__init__(parent)
            self._rows = []
            self._cols = cols
            self.itemChanged = _SignalInstance()

        def setHorizontalHeaderLabels(self, _l):
            pass

        def setEditTriggers(self, _t):
            pass

        def setSelectionBehavior(self, _b):
            pass

        def verticalHeader(self):
            return MagicMock()

        def horizontalHeader(self):
            return MagicMock()

        def setRowCount(self, n):
            if n == 0:
                self._rows.clear()

        def rowCount(self):
            return len(self._rows)

        def insertRow(self, idx):
            self._rows.insert(idx, {"items": {}, "widgets": {}})

        def setItem(self, row, col, item):
            item._col = col
            self._rows[row]["items"][col] = item

        def setCellWidget(self, row, col, widget):
            self._rows[row]["widgets"][col] = widget

        def cellWidget(self, row, col):
            return self._rows[row]["widgets"].get(col)

    class QFileDialog:
        @staticmethod
        def getSaveFileName(*_a):
            return ("", "")

    class QDialog(QWidget):
        Accepted = 1
        Rejected = 0

        class DialogCode:
            Accepted = 1
            Rejected = 0

        def __init__(self, parent=None):
            super().__init__(parent)
            self._result = 0

        def exec(self):
            return self._result

        def exec_(self):
            return self.exec()

        def accept(self):
            self._result = getattr(self, "Accepted", 1)
            self.hide()

        def reject(self):
            self._result = getattr(self, "Rejected", 0)
            self.hide()

    class _ScrollBar:
        def __init__(self):
            self._val = 0

        def value(self):
            return self._val

        def setValue(self, v):
            self._val = int(v)

    class QScrollArea(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._widget = None
            self._resizable = False
            self._scroll_bar = _ScrollBar()

        def setWidget(self, w):
            self._widget = w

        def widget(self):
            return self._widget

        def setWidgetResizable(self, b):
            self._resizable = bool(b)

        def verticalScrollBar(self):
            return self._scroll_bar

        def setHorizontalScrollBarPolicy(self, _p):
            pass

        def setVerticalScrollBarPolicy(self, _p):
            pass

        def setFrameShape(self, _s):
            pass

        def viewport(self):
            return self

    class QProgressBar(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._min = 0
            self._max = 100
            self._value = 0
            self._format = "%p%"

        def setRange(self, minimum, maximum):
            self._min = minimum
            self._max = maximum

        def setValue(self, v):
            self._value = v

        def value(self):
            return self._value

        def maximum(self):
            return self._max

        def minimum(self):
            return self._min

        def setFormat(self, fmt):
            self._format = fmt

        def format(self):
            return self._format

    class QTextEdit(QWidget):
        def __init__(self, text="", parent=None):
            super().__init__(parent)
            self._text = str(text)

        def toPlainText(self):
            return self._text

        def setPlainText(self, t):
            self._text = str(t)

        def setText(self, t):
            self._text = str(t)

        def setPlaceholderText(self, _t):
            pass

    class QGuiApplication:
        @staticmethod
        def screenAt(_pos):
            return None

        @staticmethod
        def primaryScreen():
            return None

    class QFont:
        def __init__(self, *args, **kwargs):
            pass

    class QApplication:
        def __init__(self, *args, **kwargs):
            pass

        @staticmethod
        def instance():
            return None

        def setQuitOnLastWindowClosed(self, _v):
            pass

        def setFont(self, _f):
            pass

        @staticmethod
        def processEvents():
            pass

    class QEvent:
        class Type:
            HoverMove = 129
            MouseMove = 5

    class QFontMetrics:
        def __init__(self, _font=None):
            pass

        def horizontalAdvance(self, text):
            return sum(19 if ord(c) > 127 else 10 for c in str(text))

    qt_core.QEvent = QEvent
    qt_core.QEventLoop = MagicMock
    qt_core.QObject = QObject
    qt_core.QPoint = QPoint
    qt_core.QRect = QRect
    qt_core.QSize = QSize
    qt_core.Qt = Qt
    qt_core.Signal = Signal

    class QPixmap:
        def __init__(self, w=0, h=0):
            self._w = int(w)
            self._h = int(h)

        def width(self):
            return self._w

        def height(self):
            return self._h

        def toImage(self):
            return MagicMock()

    class QCursor:
        @staticmethod
        def pos():
            return QPoint(0, 0)

    qt_gui.QColor = MagicMock
    qt_gui.QCursor = QCursor
    qt_gui.QFontMetrics = QFontMetrics
    qt_gui.QGuiApplication = QGuiApplication
    qt_gui.QFont = QFont
    qt_gui.QImage = MagicMock
    qt_gui.QPainter = MagicMock
    qt_gui.QPen = MagicMock
    qt_gui.QPixmap = QPixmap

    qt_widgets.QApplication = QApplication
    qt_widgets.QAbstractItemView = QAbstractItemView
    qt_widgets.QDialog = QDialog
    qt_widgets.QFileDialog = QFileDialog
    qt_widgets.QFrame = QFrame
    qt_widgets.QHBoxLayout = QHBoxLayout
    qt_widgets.QHeaderView = QHeaderView
    qt_widgets.QLabel = QLabel
    qt_widgets.QLayout = QLayout
    qt_widgets.QLineEdit = QLineEdit
    qt_widgets.QProgressBar = QProgressBar
    qt_widgets.QPushButton = QPushButton
    qt_widgets.QScrollArea = QScrollArea
    qt_widgets.QSizePolicy = QSizePolicy
    qt_widgets.QTableWidget = QTableWidget
    qt_widgets.QTableWidgetItem = QTableWidgetItem
    qt_widgets.QTextEdit = QTextEdit
    qt_widgets.QVBoxLayout = QVBoxLayout
    qt_widgets.QWidget = QWidget

    sys.modules["PySide6"] = qt_mod
    sys.modules["PySide6.QtCore"] = qt_core
    sys.modules["PySide6.QtGui"] = qt_gui
    sys.modules["PySide6.QtWidgets"] = qt_widgets


_install_qt_stubs_if_needed()

from PySide6.QtCore import QRect, Qt  # noqa: E402
from review.view import ReviewWindow  # noqa: E402
from ui.overlay import Overlay  # noqa: E402


class TestUiFixes(unittest.TestCase):
    def test_overlay_sentence_has_no_unsupported_ruby_tags(self):
        overlay = Overlay()
        morphs = [
            Morpheme(surface="君", lemma="君", reading="きみ", pos="名詞"),
            Morpheme(surface="が", lemma="が", reading="が", pos="助詞"),
            Morpheme(surface="好きだった", lemma="好きだ", reading="すきだった", pos="形容動詞"),
        ]
        overlay.show_result("君が好きだった", morphs, QRect(0, 0, 200, 50), translation="너를 좋아했어")
        rendered = overlay._text.text()
        self.assertNotIn("<ruby>", rendered)
        self.assertNotIn("<rt>", rendered)
        self.assertIn("君が好きだった", rendered)

    def test_review_window_star_and_delete_buttons_handle_clicked_bool(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test.db")
            try:
                store.save(Saved(lemma="食べる", surface="食べた", reading="たべた", pos="動詞"))
                win = ReviewWindow(store)
                win.reload()
                self.assertEqual(len(win._card_widgets), 1)

                # Star button on card; clicked emits checked=False
                star_btn = win._card_widgets[0].star_button
                star_btn.clicked.emit()
                self.assertEqual(store.all()[0]["starred"], 1)

                # Delete button on card; clicked emits checked=False
                del_btn = win._card_widgets[0].delete_button
                del_btn.clicked.emit()
                self.assertEqual(store.count(), 0)
            finally:
                store.close()

    def test_prefetch_completes_pending_vocab_save(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test.db")
            try:
                explainer = MagicMock()
                explainer.get_cached_explanation.return_value = None
                # Block single-word explain so prefetch resolves it first
                overlay = Overlay(dictionary=None, explainer=explainer, vocab=store)
                overlay._llm_worker = MagicMock()

                m = Morpheme(surface="食べた", lemma="食べる", reading="たべた", pos="動詞")
                overlay.show_result("ご飯を食べた", [m], QRect(0, 0, 200, 50), translation="밥을 먹었다")

                # 1. User clicks word chip -> explanation not yet in cache
                overlay._on_chip_clicked(m)
                # 2. User immediately clicks "＋ 단어장 추가 (S)" while explanation is pending
                overlay._on_add_clicked()
                self.assertIn("食べる|ご飯を食べた", overlay._pending)
                self.assertFalse(overlay._add_btn.isEnabled())

                # 3. Background prefetch finishes and delivers explanation
                overlay.update_prefetched_explanations("ご飯を食べた", {"食べる": "먹다 (과거형)"})

                # Pending save must now be committed automatically
                self.assertNotIn("食べる|ご飯を食べた", overlay._pending)
                self.assertEqual(store.count(), 1)
                self.assertEqual(store.all()[0]["explanation"], "먹다 (과거형)")
                self.assertEqual(overlay._add_btn.text(), "✓ 추가됨")
            finally:
                store.close()

    def test_esc_during_loading_cancels_subsequent_show_result(self):
        overlay = Overlay()
        rect = QRect(100, 100, 300, 80)
        overlay.show_loading(rect)
        self.assertTrue(overlay.isVisible())
        self.assertTrue(overlay._is_loading)

        # User presses ESC while loading
        esc_event = MagicMock()
        esc_event.key.return_value = Qt.Key.Key_Escape
        overlay.keyPressEvent(esc_event)
        self.assertFalse(overlay.isVisible())

        # Background worker finishes later and calls show_result
        m = Morpheme(surface="君", lemma="君", reading="きみ", pos="名詞")
        overlay.show_result("君", [m], rect, translation="너")
        # Overlay must remain hidden because user cancelled loading with ESC
        self.assertFalse(overlay.isVisible())

    def test_all_particles_or_empty_morphs_renders_without_crash(self):
        overlay = Overlay()
        rect = QRect(10, 10, 200, 50)
        # Empty morphs
        overlay.show_result("...", [], rect, translation="...")
        self.assertTrue(overlay.isVisible())
        self.assertEqual(len(overlay._chips), 0)

        # All 1-char particles
        particles = [
            Morpheme(surface="の", lemma="の", reading="の", pos="助詞"),
            Morpheme(surface="が", lemma="が", reading="が", pos="助詞"),
        ]
        overlay.show_result("のが", particles, rect, translation="~의 가")
        self.assertTrue(overlay.isVisible())
        # Falls back to display particles so user still has interactive chips
        self.assertEqual(len(overlay._chips), 2)

    def test_labels_use_plain_text_to_avoid_html_eating(self):
        overlay = Overlay()
        self.assertEqual(overlay._trans_label.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(overlay._d_kanji.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(overlay._d_llm.textFormat(), Qt.TextFormat.PlainText)

    def test_rapid_chip_clicks_prevent_duplicate_inflight_workers(self):
        explainer = MagicMock()
        explainer.get_cached_explanation.return_value = None
        overlay = Overlay(dictionary=None, explainer=explainer, vocab=None)
        overlay._llm_worker = MagicMock()

        m = Morpheme(surface="行く", lemma="行く", reading="いく", pos="動詞")
        overlay.show_result("学校へ行く", [m], QRect(0, 0, 200, 50))

        # Click the same chip 5 times quickly
        for _ in range(5):
            overlay._on_chip_clicked(m)

        key = "行く|学校へ行く"
        self.assertIn(key, overlay._inflight_keys)

    @patch.dict("sys.modules", {"pynput": MagicMock(), "pynput.keyboard": MagicMock()})
    def test_analyze_capture_falls_back_when_vision_fails(self):
        from main import _analyze_capture

        ocr = MagicMock()
        ocr.ocr.return_value = "フォールバックテキスト"
        explainer = MagicMock()
        explainer.analyze_image.side_effect = RuntimeError("Vision API 500 error")
        explainer.analyze_text.return_value = None

        text, morphs, trans = _analyze_capture("fake_img", ocr, explainer, one_shot=True)
        self.assertEqual(text, "フォールバックテキスト")
        ocr.ocr.assert_called_once_with("fake_img")

    def test_empty_capture_closes_loading_overlay_and_resets_loading_flag(self):
        overlay = Overlay()
        rect = QRect(0, 0, 100, 100)
        overlay.show_loading(rect)
        self.assertTrue(overlay.isVisible())
        self.assertTrue(overlay._is_loading)

        # When capture yields no text or fails, overlay.hide() is called
        overlay.hide()
        self.assertFalse(overlay.isVisible())
        self.assertFalse(overlay._is_loading)

    def test_toggles_persist_across_loading_and_result(self):
        overlay = Overlay()
        self.assertTrue(overlay.toggle_furigana())
        self.assertTrue(overlay.toggle_auto_watch(True))
        overlay.show_loading(QRect(0, 0, 100, 100))
        self.assertTrue(overlay._show_furigana)
        self.assertTrue(overlay._auto_watch)
        m = Morpheme(surface="猫", lemma="猫", reading="ねこ", pos="名詞")
        overlay.show_result("猫がいる", [m], QRect(0, 0, 100, 100))
        self.assertTrue(overlay._show_furigana)
        self.assertTrue(overlay._auto_watch)
        self.assertFalse(overlay.toggle_auto_watch())

    @patch.dict("sys.modules", {"pynput": MagicMock(), "pynput.keyboard": MagicMock()})
    def test_analyze_capture_prefers_ocr_for_hybrid_and_preserves_bypass_cache(self):
        from llm.backend import SceneAnalysis
        from main import _analyze_capture

        ocr = MagicMock()
        ocr.ocr.return_value = "テスト文"

        class _HybridLike:
            prefer_ocr_before_translate = True

            def __init__(self):
                self.vision_called = False
                self.seen_bypass = None

            def analyze_image(self, *args, **kwargs):
                self.vision_called = True
                return SceneAnalysis(sentence="BAD", translation="BAD")

            def analyze_text(self, text, *, bypass_cache=False):
                self.seen_bypass = bypass_cache
                return SceneAnalysis(sentence=text, translation="테스트 문장")

        expl = _HybridLike()
        text, _morphs, trans = _analyze_capture(
            "fake_img",
            ocr,
            expl,
            one_shot=True,
            bypass_cache=True,
            narrative_memory=MagicMock(
                build_prompt_context=MagicMock(
                    return_value=MagicMock(is_empty=lambda: False)
                )
            ),
        )
        self.assertFalse(expl.vision_called)
        self.assertTrue(expl.seen_bypass)
        self.assertEqual(text, "テスト文")
        self.assertEqual(trans, "테스트 문장")


if __name__ == "__main__":
    unittest.main()
