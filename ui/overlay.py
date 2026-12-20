"""형태소 및 원샷 번역 결과 오버레이 (PySide6).

개선 사항:
1. 원샷(One-Shot) 분석 연동: 캡처 직후 상단에 [일본어 원문 + 한국어 번역] 즉시 표시,
   단어 칩 클릭 시 대기 시간 0초로 한국어 문맥 설명 + 한자 글자별 풀이 표시.
2. 반응형 줄바꿈 칩 레이아웃 (FlowLayout): 가로 스크롤 없이 문장 길이에 맞춰 자동 줄바꿈.
3. 기등록 단어 배지(★): 이미 단어장에 저장된 단어는 칩에 ★ 표시 및 강조 테두리 적용.
4. 오프라인 사전 보강: KANJIDIC2 한자 뜻(meanings) 출력 복구 + JMdict 단어 사전 뜻 표시.
5. 버그 수정: RichText HTML escape 적용, 상세 패널 확장 시 화면 하단/우측 경계 이탈 자동 보정.
6. 키보드 단축키: 1~9(단어 선택), 좌/우 화살표(단어 이동), S/Enter(단어장 추가), T(번역), Esc(닫기).
"""

from __future__ import annotations

import html
import re
import threading

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics, QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from dictionary.lookup import format_kanji_breakdown
from morph.tokenizer import format_inline_furigana, get_lemma_reading, merge_morphemes
from review.card import parse_card_explanation
from review.store import Saved
from ui.controller import OverlayController, filter_display_morphs, is_detailed_explanation

_PUNCT_POS = {"補助記号", "記号", "空白"}
_HTML_TAG_RE = re.compile(r"<[^>]+>")

MIN_WINDOW_WIDTH = 460
MIN_WINDOW_HEIGHT = 120
MIN_AUTO_WIDTH = 680
MAX_AUTO_WIDTH = 1480
MIN_AUTO_WIDTH_RATIO = 0.55
MAX_AUTO_WIDTH_RATIO = 0.88
MAX_HEIGHT_RATIO = 0.85
SCREEN_MARGIN = 12
RESIZE_MARGIN = 6

_STYLE = """
#card { background: rgba(18,22,34,242); border: 1px solid rgba(100,140,240,110); border-radius: 16px; }
#titleBar { background: rgba(255,255,255,10); border-bottom: 1px solid rgba(122,162,247,45); border-top-left-radius: 10px; border-top-right-radius: 10px; }
#dragHint { color: rgba(154,165,206,155); font-size: 12px; font-family:'Malgun Gothic',sans-serif; background: transparent; }
#sentence { color:#ffffff; font-size:19px; font-weight:600; font-family:'Yu Gothic UI','Meiryo',sans-serif; line-height: 1.5; }
#transText { color:#7dcfff; font-size:16px; font-weight:500; font-family:'Malgun Gothic','Yu Gothic UI',sans-serif; padding: 2px 0; }
#closeBtn { background: transparent; color: #9aa5ce; border: 1px solid transparent; border-radius: 6px; font-size: 14px; font-weight: bold; padding: 0; }
#closeBtn:hover { background: rgba(247,118,142,50); color: #ffd9de; border: 1px solid rgba(247,118,142,140); }
#bodyScroll, #bodyWidget { background: transparent; border: none; }
QScrollBar:vertical { background: transparent; width: 7px; margin: 2px 0; }
QScrollBar::handle:vertical { background: rgba(122,162,247,110); border-radius: 3px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: rgba(122,162,247,175); }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical, QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; height: 0; }
#resizeGrip { color: rgba(154,165,206,150); font-size: 12px; padding: 0 2px; background: transparent; }
#resizeGrip:hover { color: rgba(125,207,255,220); }
#chip { background: rgba(30,36,56,220); border:1px solid rgba(122,162,247,95); border-radius:10px; }
#chip:hover { background: rgba(45,55,85,238); border:1px solid rgba(140,185,255,190); }
#chip[selected="true"] { background: rgba(45,60,95,245); border:1.5px solid rgba(122,162,247,240); }
#chip[saved="true"] { border:1px solid rgba(235,190,90,185); }
#reading { color:#8fb6ff; font-size:12px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#surface { color:#ffffff; font-size:19px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#panel { background: rgba(13,16,26,242); border:1px solid rgba(122,162,247,75); border-radius:12px; }
#detailTitle { color:#ffffff; font-size:19px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#detailKanji { color:#ffd9a0; font-size:15px; font-family:'Malgun Gothic','Yu Gothic UI','Meiryo',sans-serif; }
#detailLlm { color:#9ece6a; font-size:16px; font-family:'Malgun Gothic','Yu Gothic UI',sans-serif; line-height: 1.4; }
#hint { color:#9aa5ce; font-size:13px; font-family:'Malgun Gothic',sans-serif; }
#addBtn { background: rgba(52,115,84,238); color:#eaffea; border:1px solid rgba(115,195,145,165); border-radius:8px; padding:7px 18px; font-size:15px; font-family:'Malgun Gothic',sans-serif; }
#addBtn:hover { background: rgba(66,142,104,245); }
#addBtn:disabled { background: rgba(48,53,64,175); color:#8a9aa0; border:1px solid rgba(85,95,115,90); }
#transBtn { background: rgba(44,68,106,235); color:#dbe9ff; border:1px solid rgba(115,145,205,150); border-radius:8px; padding:5px 14px; font-size:14px; font-family:'Malgun Gothic',sans-serif; }
#transBtn:hover { background: rgba(58,88,136,245); }
#transBtn:disabled { background: rgba(48,53,64,175); color:#8a9aa0; border:1px solid rgba(85,95,115,90); }
"""


class _FlowLayout(QLayout):
    """컨테이너 폭에 맞춰 자식 위젯들을 자동으로 다음 줄로 넘기는 FlowLayout."""

    def __init__(self, parent: QWidget | None = None, h_spacing: int = 8, v_spacing: int = 8):
        super().__init__(parent)
        self._items: list = []
        self._h_space = h_spacing
        self._v_space = v_spacing

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _item_size_hint(self, item) -> QSize:
        """숨김 상태 위젯에서도 실제 칩 크기를 측정해 폭 오산 방지."""
        sz = item.sizeHint()
        if sz.width() <= 0 or sz.height() <= 0:
            w = item.widget() if hasattr(item, "widget") else None
            if w is not None and hasattr(w, "sizeHint"):
                wsz = w.sizeHint()
                if wsz.width() > 0 or wsz.height() > 0:
                    return wsz
        return sz

    def naturalWidth(self) -> int:
        """한 줄에 모두 배치했을 때 필요한 총 너비."""
        if not self._items:
            return 0
        total = sum(self._item_size_hint(item).width() for item in self._items)
        total += self._h_space * max(0, len(self._items) - 1)
        m = self.contentsMargins()
        return total + m.left() + m.right()

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0

        for item in self._items:
            sz = self._item_size_hint(item)
            next_x = x + sz.width() + self._h_space
            if next_x - self._h_space > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v_space
                next_x = x + sz.width() + self._h_space
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), sz))
            x = next_x
            line_height = max(line_height, sz.height())

        return y + line_height - rect.y() + m.bottom()


class _ClickableChip(QFrame):
    clicked = Signal(object)        # Morpheme 전달
    shift_clicked = Signal(object)  # Shift+클릭 (인접 구절 병합)
    drag_entered = Signal(object)   # 드래그 중 진입 (구절 범위 선택)

    def __init__(self, morph):
        super().__init__()
        self._m = morph

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            shift_mod = getattr(getattr(Qt, "KeyboardModifier", None), "ShiftModifier", None)
            mods = e.modifiers() if hasattr(e, "modifiers") else 0
            if shift_mod is not None and bool(mods & shift_mod):
                self.shift_clicked.emit(self._m)
            else:
                self.clicked.emit(self._m)
            e.accept()

    def enterEvent(self, e):
        self.drag_entered.emit(self._m)
        handler = getattr(super(), "enterEvent", None)
        if callable(handler) and e is not None:
            handler(e)


class _DragBar(QFrame):
    """상단 창 이동 드래그 바."""

    def __init__(self, overlay: Overlay):
        super().__init__()
        self._overlay = overlay
        self.setObjectName("titleBar")
        if hasattr(self, "setFixedHeight"):
            self.setFixedHeight(28)
        cs = getattr(Qt, "CursorShape", None)
        hand = getattr(cs, "OpenHandCursor", None) or getattr(cs, "SizeAllCursor", None)
        if hand is not None:
            self.setCursor(hand)
        self.setToolTip("드래그하여 창 이동")

    def mousePressEvent(self, e):
        if e is not None and e.button() == Qt.MouseButton.LeftButton:
            self._overlay._begin_move(self._overlay._event_global_pos(e))
            closed = getattr(getattr(Qt, "CursorShape", None), "ClosedHandCursor", None)
            if closed is not None:
                self.setCursor(closed)
            e.accept()

    def mouseMoveEvent(self, e):
        if e is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            self._overlay._update_move(self._overlay._event_global_pos(e))
            e.accept()

    def mouseReleaseEvent(self, e):
        self._overlay._end_move()
        cs = getattr(Qt, "CursorShape", None)
        hand = getattr(cs, "OpenHandCursor", None) or getattr(cs, "SizeAllCursor", None)
        if hand is not None:
            self.setCursor(hand)
        if e is not None:
            e.accept()


class _ResizeGrip(QLabel):
    """우하단 모서리 리사이즈 핸들(드래그로 크기 조절, 더블클릭으로 자동 크기 복원)."""

    def __init__(self, overlay: Overlay):
        super().__init__("◢")
        self._overlay = overlay
        self.setObjectName("resizeGrip")
        fdiag = getattr(getattr(Qt, "CursorShape", None), "SizeFDiagCursor", None)
        if fdiag is not None:
            self.setCursor(fdiag)
        self.setToolTip("드래그하여 크기 조절 · 더블클릭으로 자동 크기 복원")

    def mousePressEvent(self, e):
        if e is not None and e.button() == Qt.MouseButton.LeftButton:
            self._overlay._begin_resize({"right", "bottom"}, e)
            e.accept()

    def mouseMoveEvent(self, e):
        if e is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            self._overlay._update_resize(e)
            e.accept()

    def mouseReleaseEvent(self, e):
        self._overlay._end_resize()
        if e is not None:
            e.accept()

    def mouseDoubleClickEvent(self, e):
        if e is not None and e.button() == Qt.MouseButton.LeftButton:
            self._overlay.reset_user_size()
            e.accept()


class _LlmSignal(QObject):
    done = Signal(str, str, bool)  # (cache_key, text, ok)


class _RefineDoneSignal(QObject):
    done = Signal(str, str, str)  # (lemma, jlpt, formatted_explanation)


class Overlay(QWidget):
    cancelled = Signal()
    capture_requested = Signal()
    recapture_requested = Signal(object)  # QRect 전달
    auto_watch_toggled = Signal(bool)     # 고정 영역 자동 감시 온/오프

    def __init__(self, dictionary=None, explainer=None, vocab=None):
        super().__init__()
        self._dict = dictionary
        self._explainer = explainer
        self._vocab = vocab
        self._sentence = ""
        self._last_anchor_rect: QRect | None = None
        self._llm_cache: dict[str, str] = {}
        self._brief_cache: dict[str, str] = {}
        self._prefer_brief_keys: set[str] = set()
        self._active_kanji_fallback: str = ""
        self._trans_cache: dict[str, str] = {}      # 문장 전체 번역 (문장 → 한국어)
        self._active_key = ""
        self._current_saved: Saved | None = None    # 현재 패널에 표시된 단어(추가 후보)
        self._pending: dict[str, Saved] = {}        # 설명 대기 중인 추가 요청 (key -> Saved)
        self._chips: list[_ClickableChip] = []      # 키보드 1~9 / 좌우 이동용 칩 목록
        self._current_morphs: list = []             # 현재 문장의 전체 형태소 리스트
        self._show_furigana: bool = False           # 상단 원문 인라인 후리가나 토글
        self._auto_watch: bool = False              # 고정 대사창 자동 감시 모드
        self._drag_selecting: bool = False
        self._drag_anchor_idx: int = -1
        self._selected_idx: int = -1
        self._drag_off = None                       # 창 드래그 이동용 오프셋
        self._partial_sentence: str = ""
        self._stream_chips_sentence: str = ""
        self._user_width: int | None = None
        self._resize_edges: set[str] = set()
        self._resize_start_global: QPoint | None = None
        self._resize_start_geom: QRect | None = None
        self._history: list[dict] = []              # 최근 캡처 히스토리 (최대 10개)
        self._history_idx: int = -1
        self._max_history: int = 10
        self._controller = OverlayController(max_history=self._max_history)

        self._llm_sig = _LlmSignal()
        self._llm_sig.done.connect(self._on_llm_done)
        self._trans_sig = _LlmSignal()
        self._trans_sig.done.connect(self._on_trans_done)
        self._refine_sig = _RefineDoneSignal()
        self._refine_sig.done.connect(self._on_auto_refine_done)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        hover_attr = getattr(Qt.WidgetAttribute, "WA_Hover", None)
        if hover_attr is not None:
            self.setAttribute(hover_attr, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._max_w = MAX_AUTO_WIDTH

        self._card = QFrame(self)
        self._card.setObjectName("card")
        self._card.setMouseTracking(True)
        self._card.installEventFilter(self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._card)

        v = QVBoxLayout(self._card)
        v.setContentsMargins(14, 6, 14, 10)
        v.setSpacing(8)

        # 0) 상단 이동 드래그 바 + 닫기 버튼
        self._title_bar = _DragBar(self)
        tb_lay = QHBoxLayout(self._title_bar)
        tb_lay.setContentsMargins(10, 0, 6, 0)
        tb_lay.setSpacing(6)
        drag_hint = QLabel("⋮⋮  드래그하여 이동")
        drag_hint.setObjectName("dragHint")
        transp_attr = getattr(Qt.WidgetAttribute, "WA_TransparentForMouseEvents", None)
        if transp_attr is not None:
            drag_hint.setAttribute(transp_attr, True)

        self._close_btn = QPushButton("✕")
        self._close_btn.setObjectName("closeBtn")
        self._close_btn.setToolTip("닫기 (Esc)")
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if hasattr(self._close_btn, "setFixedSize"):
            self._close_btn.setFixedSize(24, 24)
        self._close_btn.clicked.connect(self._on_close_clicked)

        tb_lay.addWidget(drag_hint)
        tb_lay.addStretch()
        tb_lay.addWidget(self._close_btn)
        v.addWidget(self._title_bar)

        # 1) 상단 일본어 원문 (전체 폭)
        self._text = QLabel()
        self._text.setObjectName("sentence")
        self._text.setWordWrap(True)
        self._text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self._text)

        # 2) 한국어 번역 라벨 (원샷 모드에선 즉시 표시, 오프라인/온디맨드에선 버튼으로 요청)
        self._trans_label = QLabel()
        self._trans_label.setObjectName("transText")
        self._trans_label.setTextFormat(Qt.TextFormat.PlainText)
        self._trans_label.setWordWrap(True)
        self._trans_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._trans_label.hide()
        v.addWidget(self._trans_label)

        trow = QHBoxLayout()
        trow.setContentsMargins(0, 0, 0, 0)
        trow.setSpacing(6)
        self._trans_btn = QPushButton("문장 전체 번역 (T)")
        self._trans_btn.setObjectName("transBtn")
        self._trans_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._trans_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._trans_btn.clicked.connect(self._on_translate_clicked)

        self._new_capture_btn = QPushButton("✂ 새 영역 (C)")
        self._new_capture_btn.setObjectName("transBtn")
        self._new_capture_btn.setToolTip("새 영역 드래그 캡처 (Alt+C / C)")
        self._new_capture_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._new_capture_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._new_capture_btn.clicked.connect(self._on_new_capture_clicked)
        self._new_capture_btn.hide()

        self._recapture_btn = QPushButton("🔄 재캡처 (R)")
        self._recapture_btn.setObjectName("transBtn")
        self._recapture_btn.setToolTip("직전 영역 다시 캡처 (Alt+R / R)")
        self._recapture_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._recapture_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._recapture_btn.clicked.connect(self._on_recapture_clicked)
        self._recapture_btn.hide()

        self._prev_btn = QPushButton("◀")
        self._prev_btn.setObjectName("transBtn")
        self._prev_btn.setToolTip("이전 캡처 ([)")
        self._prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._prev_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._prev_btn.clicked.connect(self.show_prev_history)
        self._prev_btn.hide()

        self._next_btn = QPushButton("▶")
        self._next_btn.setObjectName("transBtn")
        self._next_btn.setToolTip("다음 캡처 (])")
        self._next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._next_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._next_btn.clicked.connect(self.show_next_history)
        self._next_btn.hide()

        self._furi_btn = QPushButton("후리가나 (F)")
        self._furi_btn.setObjectName("transBtn")
        self._furi_btn.setCheckable(True)
        self._furi_btn.setChecked(False)
        self._furi_btn.setToolTip("상단 일본어 원문 읽기(후리가나) 표시 전환 (F)")
        self._furi_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._furi_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._furi_btn.clicked.connect(lambda _checked=False: self.toggle_furigana())
        self._furi_btn.hide()

        self._watch_btn = QPushButton("👁 자동 감시 (W)")
        self._watch_btn.setObjectName("transBtn")
        self._watch_btn.setCheckable(True)
        self._watch_btn.setChecked(False)
        self._watch_btn.setToolTip("직전 대사창 변화 감지 시 자동 번역 (W)")
        self._watch_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._watch_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._watch_btn.clicked.connect(lambda _checked=False: self.toggle_auto_watch())
        self._watch_btn.hide()

        trow.addWidget(self._trans_btn)
        trow.addWidget(self._furi_btn)
        trow.addWidget(self._watch_btn)
        trow.addStretch()
        trow.addWidget(self._prev_btn)
        trow.addWidget(self._next_btn)
        trow.addWidget(self._new_capture_btn)
        trow.addWidget(self._recapture_btn)
        v.addLayout(trow)

        # 3) 본문 스크롤 영역 (단어 칩 + 하단 상세 패널을 안전 높이 내로 수용)
        self._body_scroll = QScrollArea()
        self._body_scroll.setObjectName("bodyScroll")
        self._body_scroll.setWidgetResizable(True)
        no_frame = getattr(getattr(QFrame, "Shape", None), "NoFrame", 0)
        self._body_scroll.setFrameShape(no_frame)
        sb_policy = getattr(Qt, "ScrollBarPolicy", None)
        if sb_policy is not None:
            self._body_scroll.setHorizontalScrollBarPolicy(sb_policy.ScrollBarAlwaysOff)
            self._body_scroll.setVerticalScrollBarPolicy(sb_policy.ScrollBarAsNeeded)
        self._body_scroll.setMinimumHeight(0)
        self._body_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )

        self._body_widget = QWidget()
        self._body_widget.setObjectName("bodyWidget")
        self._body_widget.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        body_v = QVBoxLayout(self._body_widget)
        body_v.setContentsMargins(0, 0, 2, 0)
        body_v.setSpacing(8)
        body_v.setAlignment(Qt.AlignmentFlag.AlignTop)

        # 중단 단어 칩 영역 (자동 줄바꿈 FlowLayout)
        self._chip_host = QWidget()
        self._chip_host.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self._chip_flow = _FlowLayout(self._chip_host, h_spacing=6, v_spacing=6)
        self._chip_flow.setContentsMargins(2, 2, 2, 2)
        body_v.addWidget(self._chip_host)

        # 4) 하단 상세 패널 (단어 클릭 시 표시)
        self._panel = QFrame()
        self._panel.setObjectName("panel")
        pv = QVBoxLayout(self._panel)
        pv.setContentsMargins(14, 12, 14, 12)
        pv.setSpacing(7)
        self._d_title = QLabel()
        self._d_title.setObjectName("detailTitle")
        self._d_title.setTextFormat(Qt.TextFormat.RichText)
        self._d_title.setWordWrap(True)

        self._d_kanji = QLabel()
        self._d_kanji.setObjectName("detailKanji")
        self._d_kanji.setTextFormat(Qt.TextFormat.PlainText)
        self._d_kanji.setWordWrap(True)

        self._d_llm = QLabel()
        self._d_llm.setObjectName("detailLlm")
        self._d_llm.setTextFormat(Qt.TextFormat.PlainText)
        self._d_llm.setWordWrap(True)
        self._d_llm.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        for w in (self._d_title, self._d_kanji, self._d_llm):
            pv.addWidget(w)

        addrow = QHBoxLayout()
        addrow.setContentsMargins(0, 4, 0, 0)
        self._add_btn = QPushButton("＋ 단어장 추가 (S)")
        self._add_btn.setObjectName("addBtn")
        self._add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._add_btn.clicked.connect(self._on_add_clicked)
        self._add_status = QLabel("")
        self._add_status.setObjectName("hint")
        addrow.addWidget(self._add_btn)
        addrow.addWidget(self._add_status)
        addrow.addStretch()
        pv.addLayout(addrow)
        self._panel.hide()
        body_v.addWidget(self._panel)

        self._body_scroll.setWidget(self._body_widget)
        v.addWidget(self._body_scroll, 1)

        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 0, 0)
        grip_row.setSpacing(0)
        grip_row.addStretch()
        self._resize_grip = _ResizeGrip(self)
        grip_row.addWidget(self._resize_grip)
        v.addLayout(grip_row)

        self._is_loading: bool = False
        self._cancelled: bool = False
        self._inflight_keys: set[str] = set()
        self.setStyleSheet(_STYLE)

    def _sync_controller_state(self) -> None:
        st = self._controller.state
        self._sentence = st.sentence
        self._partial_sentence = st.partial_sentence
        self._stream_chips_sentence = st.stream_chips_sentence
        self._is_loading = st.is_loading
        self._cancelled = st.cancelled
        self._current_morphs = st.current_morphs
        self._history = st.history
        self._history_idx = st.history_idx
        self._show_furigana = st.show_furigana
        self._auto_watch = st.auto_watch

    def _apply_noactivate_style(self) -> None:
        """Windows 외부 비침투 오버레이 유지: 포커스 미탈취(WS_EX_NOACTIVATE) 보조 적용."""
        import sys

        if sys.platform != "win32" or not hasattr(self, "winId"):
            return
        try:
            import ctypes
            from ctypes import wintypes

            GWL_EXSTYLE = -20
            WS_EX_NOACTIVATE = 0x08000000
            hwnd = int(self.winId())
            if not hwnd:
                return
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.GetWindowLongW.restype = ctypes.c_long
            user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
            user32.SetWindowLongW.restype = ctypes.c_long
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if not (ex_style & WS_EX_NOACTIVATE):
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_NOACTIVATE)
        except Exception:  # noqa: BLE001, S110
            pass

    # ---------- 로딩 및 결과 표시 ----------
    def show_loading(self, rect: QRect) -> None:
        """캡처 완료 직후(0.1s) 캡처 위치에 로딩 오버레이 창을 즉시 표시."""
        self._controller.begin_loading()
        self._sync_controller_state()
        self._last_anchor_rect = rect
        self._title_bar.show()
        self._text.setText("<span style='color:#7aa2f7;font-size:18px;'>⚡ <b>인식 및 번역 중…</b></span>")
        self._trans_label.clear()
        self._trans_label.hide()
        self._trans_btn.hide()
        self._furi_btn.hide()
        self._watch_btn.hide()
        self._new_capture_btn.hide()
        self._recapture_btn.hide()
        self._prev_btn.hide()
        self._next_btn.hide()
        self._panel.hide()
        self._chip_host.hide()
        self._body_scroll.hide()
        self._resize_grip.hide()
        self._place(rect, is_loading=True)
        self.show()
        self.raise_()
        self.activateWindow()

    def show_sentence_chips(self, text: str, morphs: list, rect: QRect) -> None:
        """2단계 스트리밍 1단계: 번역 스트리밍 중 원문 + 로컬 단어 칩을 즉시 렌더링."""
        self._controller.state.cancelled = self._cancelled
        if not self._controller.apply_sentence_chips(text, morphs):
            return
        self._sync_controller_state()
        self._last_anchor_rect = rect
        self._title_bar.show()
        self._render_sentence_text()
        self._panel.hide()
        self._current_saved = None
        self._active_key = ""
        self._selected_idx = -1
        self._body_scroll.show()
        self._chip_host.show()
        self._resize_grip.show()
        self._furi_btn.show()
        self._new_capture_btn.show()
        self._trans_btn.hide()
        if rect is not None:
            self._recapture_btn.show()
            self._watch_btn.show()
        else:
            self._recapture_btn.hide()
            self._watch_btn.hide()
        if not self._trans_label.text().strip():
            self._trans_label.setText("⏳ 번역 중…")
            self._trans_label.show()
        self._render_chips(text, morphs, _from_history=False)
        self._place(rect)
        self.show()
        self.raise_()
        self.activateWindow()

    def show_partial_translation(self, sentence: str, translation: str, rect: QRect) -> None:
        """스트리밍 응답 중 원문과 한국어 번역문이 생성되는 즉시 선행 표시."""
        st = self._controller.state
        st.cancelled = self._cancelled
        st.is_loading = self._is_loading
        st.stream_chips_sentence = self._stream_chips_sentence
        if not self._controller.apply_partial_translation(sentence, translation):
            return
        self._partial_sentence = st.partial_sentence
        if sentence and self._stream_chips_sentence != sentence:
            self._text.setText(html.escape(sentence).replace("\n", "<br>"))
        if translation:
            self._trans_label.setText(translation)
            self._trans_label.show()
        self._relayout(
            recompute_width=(self._user_width is None and not self._stream_chips_sentence)
        )

    def _render_chips(self, text: str, morphs: list, *, _from_history: bool = False) -> None:
        # 기존 칩 정리
        self._chips.clear()
        while self._chip_flow.count() > 0:
            item = self._chip_flow.takeAt(0)
            w = item.widget() if item else None
            if w is not None:
                w.deleteLater()

        # 단어장에 이미 등록된 표제어 집합 조회
        saved_lemmas: set[str] = set()
        if self._vocab is not None and hasattr(self._vocab, "get_saved_lemmas"):
            try:
                saved_lemmas = self._vocab.get_saved_lemmas()
            except Exception:
                saved_lemmas = set()

        # 구두점 및 1글자 단순 조사는 단어 칩에서 제외(상단 원문에서 이미 보임).
        display_morphs = filter_display_morphs(morphs)

        for m in display_morphs:
            # 원샷 분석에서 넘어온 단어별 요약 설명은 즉시 미리보기용(_brief_cache)에 적재하고,
            # 이미 구조화된 상세 풀이인 경우에만 _llm_cache에 적재한다.
            base_word, _ = self._base_word_and_reading(m)
            pre_meaning = getattr(m, "meaning", "")
            if base_word:
                m_key = f"{base_word}|{text}"
                if pre_meaning:
                    if self._is_detailed_explanation(pre_meaning):
                        self._prefer_brief_keys.discard(m_key)
                        self._llm_cache[m_key] = pre_meaning
                    else:
                        self._llm_cache.pop(m_key, None)
                        self._brief_cache[m_key] = pre_meaning
                        if not _from_history:
                            self._prefer_brief_keys.add(m_key)
                elif not _from_history:
                    self._llm_cache.pop(m_key, None)
                    self._brief_cache.pop(m_key, None)
                    self._prefer_brief_keys.discard(m_key)
            is_saved = bool(base_word and base_word in saved_lemmas)
            chip = self._make_chip(m, is_saved=is_saved)
            self._chips.append(chip)
            self._chip_flow.addWidget(chip)
            chip.show()
            if hasattr(chip, "ensurePolished"):
                chip.ensurePolished()

    def show_result(
        self,
        text: str,
        morphs: list,
        rect: QRect,
        translation: str = "",
        _from_history: bool = False,
    ):
        was_visible = self.isVisible()
        st = self._controller.state
        st.cancelled = self._cancelled
        st.is_loading = self._is_loading
        st.stream_chips_sentence = self._stream_chips_sentence
        st.current_morphs = list(self._current_morphs)
        st.history = self._history
        st.history_idx = self._history_idx
        self._controller.display_morphs = [c._m for c in self._chips]
        outcome = self._controller.apply_result(
            text, morphs, rect, translation=translation, from_history=_from_history
        )
        self._sync_controller_state()
        if not outcome["accepted"]:
            return
        reuse_chips = bool(outcome["reuse_chips"])
        self._last_anchor_rect = rect
        self._title_bar.show()

        self._render_sentence_text()
        if not reuse_chips:
            self._panel.hide()
            self._current_saved = None
            self._active_key = ""
            self._selected_idx = -1
        self._body_scroll.show()
        self._chip_host.show()
        self._resize_grip.show()
        self._furi_btn.show()
        self._new_capture_btn.show()

        if rect is not None:
            self._recapture_btn.show()
            self._watch_btn.show()
        else:
            self._recapture_btn.hide()
            self._watch_btn.hide()
        self._update_history_buttons()

        # 번역 표시 처리: 원샷 결과나 캐시에 번역이 있으면 즉시 표시하고 버튼은 숨김
        cached_tr = (translation or "").strip() or self._trans_cache.get(text, "")
        if cached_tr:
            self._trans_cache[text] = cached_tr
            self._trans_label.setText(cached_tr)
            self._trans_label.show()
            self._trans_btn.hide()
        else:
            self._trans_label.clear()
            self._trans_label.hide()
            self._trans_btn.setEnabled(True)
            self._trans_btn.setText("문장 전체 번역 (T)")
            self._trans_btn.show()

        if not reuse_chips:
            self._render_chips(text, morphs, _from_history=_from_history)

        if reuse_chips or (_from_history and was_visible):
            self._relayout(recompute_width=False)
        else:
            self._place(rect)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    @staticmethod
    def _base_word_and_reading(m) -> tuple[str, str]:
        surf = (getattr(m, "surface", "") or "").strip()
        lemma = (getattr(m, "lemma", "") or "").strip() or surf
        raw_read = (getattr(m, "reading", "") or "").strip()
        if raw_read == "*":
            raw_read = ""
        if lemma and surf and lemma != surf:
            reading = get_lemma_reading(lemma, raw_read)
        else:
            reading = raw_read or get_lemma_reading(lemma, "")
        return lemma, reading

    def _make_chip(self, m, is_saved: bool = False) -> _ClickableChip:
        chip = _ClickableChip(m)
        chip.setObjectName("chip")
        chip.setCursor(Qt.CursorShape.PointingHandCursor)
        if is_saved:
            chip.setProperty("saved", "true")
        lay = QVBoxLayout(chip)
        lay.setContentsMargins(9, 4, 9, 4)
        lay.setSpacing(1)
        base_word, base_reading = self._base_word_and_reading(m)
        reading_txt = base_reading if (base_reading and base_reading != base_word and base_reading != "*") else " "
        reading = QLabel(reading_txt)
        reading.setObjectName("reading")
        reading.setAlignment(Qt.AlignmentFlag.AlignCenter)

        surf_txt = f"★ {base_word}" if is_saved else base_word
        surface = QLabel(surf_txt)
        surface.setObjectName("surface")
        surface.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chip._surface_label = surface
        lay.addWidget(reading)
        lay.addWidget(surface)

        tip_parts = [f"기본형: {base_word}"]
        if m.surface and m.surface != base_word:
            tip_parts.append(f"원문: {m.surface}")
        if m.pos:
            tip_parts.append(m.pos)
        if getattr(m, "meaning", ""):
            tip_parts.append(m.meaning)
        chip.setToolTip(" · ".join(tip_parts))
        chip.clicked.connect(self._on_chip_clicked)
        chip.shift_clicked.connect(self._on_chip_shift_clicked)
        chip.drag_entered.connect(self._on_chip_drag_entered)
        return chip

    def _render_sentence_text(self) -> None:
        if not self._sentence:
            self._text.setText("")
            return
        if self._show_furigana and self._current_morphs:
            self._text.setText(format_inline_furigana(self._sentence, self._current_morphs))
        else:
            self._text.setText(html.escape(self._sentence).replace("\n", "<br>"))

    def toggle_furigana(self) -> bool:
        """상단 일본어 원문 인라인 후리가나 표시 토글."""
        self._controller.toggle_furigana()
        self._sync_controller_state()
        self._furi_btn.setChecked(self._show_furigana)
        self._render_sentence_text()
        self._relayout()
        return self._show_furigana

    def _highlight_selected_chip(self, target_morph) -> None:
        for idx, chip in enumerate(self._chips):
            selected = chip._m is target_morph
            if selected:
                self._selected_idx = idx
            chip.setProperty("selected", "true" if selected else "false")
            chip.style().unpolish(chip)
            chip.style().polish(chip)

    def _highlight_chip_range(self, lo: int, hi: int) -> None:
        for idx, chip in enumerate(self._chips):
            selected = lo <= idx <= hi
            chip.setProperty("selected", "true" if selected else "false")
            chip.style().unpolish(chip)
            chip.style().polish(chip)

    def _on_chip_shift_clicked(self, m) -> None:
        target_idx = next((i for i, c in enumerate(self._chips) if c._m is m), -1)
        if target_idx < 0:
            return
        if self._selected_idx < 0 or self._selected_idx == target_idx:
            self._on_chip_clicked(m)
            return
        self.select_chip_range(self._selected_idx, target_idx)

    def select_chip_range(self, start_idx: int, end_idx: int) -> None:
        """연속된 칩 범위(start_idx..end_idx)를 하나의 구절로 병합하여 설명/저장 패널 표시."""
        if not self._chips:
            return
        lo = max(0, min(start_idx, end_idx))
        hi = min(len(self._chips) - 1, max(start_idx, end_idx))
        if lo == hi:
            self._on_chip_clicked(self._chips[lo]._m)
            return
        self._highlight_chip_range(lo, hi)
        phrase_morph = merge_morphemes([self._chips[i]._m for i in range(lo, hi + 1)])
        self._open_detail_for_morph(phrase_morph)

    def begin_chip_drag(self, start_idx: int) -> None:
        if 0 <= start_idx < len(self._chips):
            self._drag_selecting = True
            self._drag_anchor_idx = start_idx

    def drag_chip_to(self, end_idx: int) -> None:
        if not self._drag_selecting or self._drag_anchor_idx < 0:
            return
        if 0 <= end_idx < len(self._chips):
            self.select_chip_range(self._drag_anchor_idx, end_idx)

    def end_chip_drag(self) -> None:
        self._drag_selecting = False
        self._drag_anchor_idx = -1

    def _on_chip_drag_entered(self, m) -> None:
        if not self._drag_selecting:
            return
        target_idx = next((i for i, c in enumerate(self._chips) if c._m is m), -1)
        if target_idx >= 0:
            self.drag_chip_to(target_idx)

    def toggle_auto_watch(self, enabled: bool | None = None) -> bool:
        """고정 대사창 자동 감시 모드(W) 온/오프."""
        self._controller.toggle_auto_watch(enabled)
        self._sync_controller_state()
        self._watch_btn.setChecked(self._auto_watch)
        self.auto_watch_toggled.emit(self._auto_watch)
        return self._auto_watch

    # ---------- 칩 클릭 → 상세 + 저장 + LLM ----------
    def _on_chip_clicked(self, m):
        self._highlight_selected_chip(m)
        self._open_detail_for_morph(m)

    @staticmethod
    def _is_detailed_explanation(text: str) -> bool:
        return is_detailed_explanation(text)

    def _render_detail_text(self, explanation: str, fallback_kanji: str = "") -> None:
        if self._is_detailed_explanation(explanation):
            parsed = parse_card_explanation(explanation)
            # 오프라인 사전(jamdict + hanja_kr.json)이 있으면 LLM의 [한자]로 덮어쓰지 않고 음독/훈독을 그대로 보존
            kanji_txt = fallback_kanji or parsed["kanji"]
            self._d_kanji.setText(kanji_txt)
            self._d_kanji.setVisible(bool(kanji_txt))
            body_lines = []
            if parsed["meaning"]:
                body_lines.append(f"[핵심] {parsed['meaning']}")
            if parsed["nuance"]:
                body_lines.append(f"[문맥] {parsed['nuance']}")
            self._d_llm.setText("\n".join(body_lines) if body_lines else explanation)
        else:
            self._d_kanji.setText(fallback_kanji)
            self._d_kanji.setVisible(bool(fallback_kanji))
            self._d_llm.setText(explanation)

    def _open_detail_for_morph(self, m):
        base_word, base_reading = self._base_word_and_reading(m)
        orig_surf = (getattr(m, "surface", "") or "").strip()

        # HTML 특수문자(<, >, &) 이스케이프로 렌더링 깨짐 방지
        esc_surf = html.escape(base_word)
        esc_read = html.escape(base_reading)
        esc_pos = html.escape(m.pos or "")
        meta_parts = []
        if orig_surf and orig_surf != base_word:
            meta_parts.append(f"원문: {html.escape(orig_surf)}")
        if esc_pos:
            meta_parts.append(esc_pos)
        meta = " · ".join(meta_parts)

        self._d_title.setText(
            f"{esc_surf}　<span style='color:#8fb6ff'>{esc_read}</span>"
            f"　<span style='color:#9aa0ad;font-size:16px'>{meta}</span>"
        )
        kanji_text = getattr(m, "kanji", "") or self._format_kanji(base_word)
        self._active_kanji_fallback = kanji_text
        self._d_kanji.setText(kanji_text)
        self._d_kanji.setVisible(bool(kanji_text))

        key = f"{base_word}|{self._sentence}"
        self._active_key = key

        detailed = self._llm_cache.get(key) or ""
        brief = self._brief_cache.get(key) or getattr(m, "meaning", "") or ""
        if self._is_detailed_explanation(brief) and not detailed:
            detailed = brief
        if not detailed and self._explainer is not None:
            detail_fn = getattr(self._explainer, "get_cached_detail_explanation", None)
            if callable(detail_fn) and key not in self._prefer_brief_keys:
                cand = detail_fn(base_word, self._sentence) or detail_fn(orig_surf, self._sentence)
                if isinstance(cand, str) and cand:
                    detailed = cand
            if not detailed:
                exp_fn = getattr(self._explainer, "get_cached_explanation", None)
                if callable(exp_fn):
                    cand = exp_fn(base_word, self._sentence) or exp_fn(orig_surf, self._sentence)
                    if isinstance(cand, str) and cand:
                        if self._is_detailed_explanation(cand):
                            detailed = cand
                        elif not brief:
                            brief = cand
        if detailed:
            self._llm_cache[key] = detailed
        if brief:
            self._brief_cache[key] = brief

        self._current_saved = self._controller.build_saved_entry(
            m,
            base_word=base_word,
            reading=base_reading,
            explanation=(detailed or brief),
            sentence=self._sentence,
        )
        has_vocab = self._vocab is not None
        already_saved = False
        if has_vocab and hasattr(self._vocab, "has_lemma"):
            try:
                already_saved = self._vocab.has_lemma(base_word)
            except Exception:
                already_saved = False

        self._add_btn.setEnabled(has_vocab)
        self._add_btn.setText("＋ 단어장 갱신 (S)" if already_saved else "＋ 단어장 추가 (S)")
        self._add_status.setText(
            "이미 단어장에 등록된 단어입니다" if already_saved else ("" if has_vocab else "(단어장 비활성)")
        )

        # 한국어 설명 표시: 상세 풀이 또는 원샷 요약 뜻이 있으면 추가 API 호출 없이 즉시 표시
        if detailed:
            self._render_detail_text(detailed, kanji_text)
        elif brief:
            self._render_detail_text(brief, kanji_text)
        elif self._explainer is None:
            self._d_llm.setText("한국어 설명: .env 에 GEMINI_API_KEY 또는 OPENAI_API_KEY 를 넣으면 표시됨")
        else:
            self._d_llm.setText("⏳ 문맥 설명 생성 중… (완료 시 즉시 갱신)")
            if key not in self._inflight_keys:
                self._inflight_keys.add(key)
                threading.Thread(
                    target=self._llm_worker, args=(key, base_word, self._sentence), daemon=True
                ).start()

        self._panel.show()
        self._relayout()

    def _format_kanji(self, text: str) -> str:
        """오프라인 한자 분해: 한국어 훈음(또는 음) + 음독 + 훈독(영어 뜻 제외)."""
        if not self._dict:
            return ""
        return format_kanji_breakdown(text, self._dict)

    def _llm_worker(self, key: str, word: str, sentence: str):
        try:
            raw = None
            detail_fn = getattr(self._explainer, "explain_detail", None)
            if callable(detail_fn):
                cand = detail_fn(word, sentence)
                if isinstance(cand, str):
                    raw = cand
            if raw is None:
                cand = self._explainer.explain(word, sentence)
                if isinstance(cand, str):
                    raw = cand
            txt = (raw or "").strip()
            ok = bool(txt)
            if not ok:
                txt = "(빈 응답)"
        except Exception as e:  # noqa: BLE001
            txt, ok = f"(설명 실패: {e})", False
        self._llm_sig.done.emit(key, txt, ok)

    def _on_llm_done(self, key: str, text: str, ok: bool):
        self._inflight_keys.discard(key)
        if ok:
            self._llm_cache[key] = text
        pending = self._pending.pop(key, None)
        if pending is not None and self._vocab is not None:
            if ok:
                pending.explanation = text
                self._commit_save(pending, announce=(key == self._active_key))
            elif key == self._active_key:
                self._add_btn.setEnabled(True)
                self._add_btn.setText("＋ 단어장 추가 (S)")
                self._add_status.setText("설명 실패 — 다시 시도")
        if key == self._active_key:
            if ok:
                self._render_detail_text(text, self._active_kanji_fallback)
                if self._current_saved is not None:
                    self._current_saved.explanation = text
            else:
                brief = self._brief_cache.get(key, "")
                if brief:
                    self._render_detail_text(brief, self._active_kanji_fallback)
                else:
                    self._d_llm.setText(text)
            self._relayout()

    def update_prefetched_explanations(self, sentence: str, explanations: dict[str, str]) -> None:
        """백그라운드 프리페치가 완료되었을 때 캐시 적재 및 현재 열려있는 칩의 설명 실시간 갱신."""
        if not explanations:
            return
        for word, exp in explanations.items():
            if exp:
                key = f"{word}|{sentence}"
                if self._is_detailed_explanation(exp):
                    self._llm_cache[key] = exp
                else:
                    self._brief_cache[key] = exp
                pending = self._pending.pop(key, None)
                if pending is not None and self._vocab is not None:
                    pending.explanation = exp
                    self._commit_save(pending, announce=(key == self._active_key))
        # 현재 선택된 단어가 이 문장의 단어이고 설명 패널이 열려 있으면 즉시 갱신
        if self._sentence == sentence and self._widget_shown(self._panel):
            val = self._llm_cache.get(self._active_key) or self._brief_cache.get(self._active_key)
            if val:
                if self._active_key in self._inflight_keys and not self._is_detailed_explanation(val):
                    self._d_llm.setText(f"{val}\n⏳ 상세 문맥 설명 불러오는 중…")
                else:
                    self._render_detail_text(val, self._active_kanji_fallback)
                if self._current_saved:
                    self._current_saved.explanation = val
                self._relayout()

    # ---------- 문장 전체 번역 ----------
    def _on_translate_clicked(self):
        sentence = self._sentence
        if not sentence:
            return
        if sentence in self._trans_cache:
            self._show_translation(self._trans_cache[sentence])
            self._trans_btn.hide()
            return
        if self._explainer is None:
            self._show_translation("문장 번역: .env 에 API 키를 넣으면 표시됨")
            return
        self._trans_btn.setEnabled(False)
        self._trans_btn.setText("번역 중…")
        self._show_translation("문장 번역: 불러오는 중…")
        threading.Thread(
            target=self._trans_worker, args=(sentence,), daemon=True
        ).start()

    def _trans_worker(self, sentence: str):
        try:
            txt = (self._explainer.translate(sentence) or "").strip()
            ok = bool(txt)
            if not ok:
                txt = "(빈 응답)"
        except Exception as e:  # noqa: BLE001
            txt, ok = f"(번역 실패: {e})", False
        self._trans_sig.done.emit(sentence, txt, ok)

    def _on_trans_done(self, sentence: str, text: str, ok: bool):
        if ok:
            self._trans_cache[sentence] = text
        if sentence == self._sentence:
            self._show_translation(text)
            if ok:
                self._trans_btn.hide()
            else:
                self._trans_btn.setEnabled(True)
                self._trans_btn.setText("문장 전체 번역 (T)")
            self._relayout()

    def _show_translation(self, text: str):
        self._trans_label.setText(text)
        self._trans_label.show()
        self._relayout()

    def _on_add_clicked(self):
        if self._vocab is None or self._current_saved is None:
            return
        key = self._active_key
        cached = (
            self._llm_cache.get(key)
            or self._brief_cache.get(key)
            or self._current_saved.explanation
        )
        if cached:
            self._current_saved.explanation = cached
            self._commit_save(self._current_saved, announce=True)
        elif self._explainer is not None:
            self._pending[key] = self._current_saved
            self._add_btn.setEnabled(False)
            self._add_btn.setText("⏳ 설명 기다리는 중…")
            self._add_status.setText("")
            if key not in self._inflight_keys:
                self._inflight_keys.add(key)
                threading.Thread(
                    target=self._llm_worker,
                    args=(key, self._current_saved.lemma, self._sentence),
                    daemon=True,
                ).start()
        else:
            self._commit_save(self._current_saved, announce=True)

    def _commit_save(self, saved: Saved, announce: bool):
        try:
            self._vocab.save(saved)
            # 방금 저장된 단어 칩도 즉시 ★ 배지로 갱신 (정제는 단어장 오픈 시 일괄 수행)
            for chip in self._chips:
                chip_base = (
                    getattr(chip._m, "lemma", "") or getattr(chip._m, "surface", "") or ""
                ).strip()
                if chip_base == saved.lemma or chip._m.lemma == saved.lemma:
                    chip.setProperty("saved", "true")
                    if hasattr(chip, "_surface_label"):
                        chip._surface_label.setText(f"★ {chip_base or saved.lemma}")
                    chip.style().unpolish(chip)
                    chip.style().polish(chip)
            if announce:
                self._add_btn.setText("✓ 추가됨")
                self._add_btn.setEnabled(False)
                self._add_status.setText(f"단어장 {self._vocab.count()}개")
        except Exception as e:  # noqa: BLE001
            self._add_status.setText(f"저장 실패: {e}")

    def _on_auto_refine_done(self, lemma: str, jlpt: str, formatted: str) -> None:
        if self._sentence:
            self._llm_cache[f"{lemma}|{self._sentence}"] = formatted
        if (
            self._current_saved is not None
            and self._current_saved.lemma == lemma
        ):
            self._current_saved.explanation = formatted
            self._current_saved.jlpt = jlpt
            if self._widget_shown(self._panel):
                self._render_detail_text(formatted, self._active_kanji_fallback)
                self._relayout()

    # ---------- 히스토리 탐색 및 직전 영역 재캡처 ----------
    def _update_history_buttons(self) -> None:
        if len(self._history) <= 1:
            self._prev_btn.hide()
            self._next_btn.hide()
            return
        self._prev_btn.show()
        self._next_btn.show()
        self._prev_btn.setEnabled(self._history_idx > 0)
        self._next_btn.setEnabled(self._history_idx < len(self._history) - 1)

    def has_history(self) -> bool:
        return bool(self._history)

    def show_last_result(self) -> bool:
        """히스토리의 가장 최근 캡처 결과를 다시 표시."""
        entry = self._controller.get_last_history()
        if entry is None:
            return False
        self._sync_controller_state()
        self.show_result(
            entry["text"],
            entry["morphs"],
            entry["rect"],
            translation=entry.get("translation", ""),
            _from_history=True,
        )
        return True

    def show_prev_history(self) -> bool:
        entry = self._controller.get_prev_history()
        if entry is None:
            return False
        self._sync_controller_state()
        self.show_result(
            entry["text"],
            entry["morphs"],
            entry["rect"],
            translation=entry.get("translation", ""),
            _from_history=True,
        )
        return True

    def show_next_history(self) -> bool:
        entry = self._controller.get_next_history()
        if entry is None:
            return False
        self._sync_controller_state()
        self.show_result(
            entry["text"],
            entry["morphs"],
            entry["rect"],
            translation=entry.get("translation", ""),
            _from_history=True,
        )
        return True

    def _on_new_capture_clicked(self) -> None:
        if self._is_loading or self._stream_chips_sentence:
            return
        self.capture_requested.emit()

    def _on_recapture_clicked(self) -> None:
        if self._is_loading or self._stream_chips_sentence or self._last_anchor_rect is None:
            return
        self.recapture_requested.emit(self._last_anchor_rect)

    # ---------- 배치 · 화면 경계 보정 · 자유 크기 조절 ----------
    def _on_close_clicked(self) -> None:
        was_active = self._controller.cancel()
        self._sync_controller_state()
        self._end_resize()
        self._drag_off = None
        self.hide()
        if was_active:
            self.cancelled.emit()

    @staticmethod
    def _widget_shown(w) -> bool:
        if w is None:
            return False
        if hasattr(w, "isHidden"):
            return not w.isHidden()
        return bool(w.isVisible())

    def _screen_bounds_for_point(self, pt: QPoint | None) -> QRect | None:
        screen = None
        if pt is not None:
            screen = QGuiApplication.screenAt(pt)
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return None
        return screen.availableGeometry()

    def _size_bounds_for_screen(self, sg: QRect | None) -> tuple[int, int, int, int]:
        if sg is None:
            return MIN_WINDOW_WIDTH, MAX_AUTO_WIDTH, MIN_WINDOW_HEIGHT, 900
        max_w = max(280, sg.width() - SCREEN_MARGIN * 2)
        min_w = min(MIN_WINDOW_WIDTH, max_w)
        max_h = max(240, int(sg.height() * MAX_HEIGHT_RATIO))
        min_h = min(MIN_WINDOW_HEIGHT, max_h)
        return min_w, max_w, min_h, max_h

    def _apply_size_bounds(self, sg: QRect | None) -> None:
        min_w, max_w, min_h, max_h = self._size_bounds_for_screen(sg)
        if hasattr(self, "setMinimumSize"):
            self.setMinimumSize(min_w, min_h)
        if hasattr(self, "setMaximumSize"):
            self.setMaximumSize(max_w, max_h)

    def _estimate_text_width(self, text: str, font_px: int, widget=None) -> int:
        if not text:
            return 0
        plain = _HTML_TAG_RE.sub("", html.unescape(text))
        lines = [ln.strip() for ln in plain.splitlines() if ln.strip()]
        if not lines:
            return 0
        longest = max(lines, key=len)
        if widget is not None and hasattr(widget, "font"):
            try:
                fm = QFontMetrics(widget.font())
                adv = int(fm.horizontalAdvance(longest))
            except (AttributeError, TypeError, RuntimeError):
                adv = 0
            if adv > 0:
                return adv
        return int(sum(font_px if ord(ch) > 127 else font_px * 0.58 for ch in longest))

    def _compute_auto_width(self, sg: QRect, rect: QRect | None, is_loading: bool = False) -> int:
        min_w, max_screen_w, _, _ = self._size_bounds_for_screen(sg)
        max_auto_w = min(MAX_AUTO_WIDTH, int(sg.width() * MAX_AUTO_WIDTH_RATIO), max_screen_w)
        min_auto_w = min(max_auto_w, max(MIN_AUTO_WIDTH, int(sg.width() * MIN_AUTO_WIDTH_RATIO)))

        if self._user_width is not None:
            return max(min_w, min(self._user_width, max_screen_w))

        if is_loading and not self._partial_sentence and not self._widget_shown(self._trans_label):
            rect_w = rect.width() if rect is not None else 0
            loading_min = min(min_w, max_auto_w)
            return max(loading_min, min(max(loading_min, rect_w), max_auto_w))

        chip_need = (self._chip_flow.naturalWidth() + 56) if self._chip_flow.count() > 0 else 0
        sent_src = self._sentence or self._partial_sentence or self._text.text()
        sent_need = self._estimate_text_width(sent_src, 19, self._text) + 92
        trans_need = (
            self._estimate_text_width(self._trans_label.text(), 16, self._trans_label) + 56
            if self._widget_shown(self._trans_label)
            else 0
        )
        rect_need = (rect.width() + 24) if rect is not None else 0
        need = max(chip_need, sent_need, trans_need, rect_need, min_auto_w)
        return max(min_auto_w, min(need, max_auto_w))

    def _height_for_width(self, w, width: int) -> int:
        if not self._widget_shown(w):
            return 0
        if hasattr(w, "hasHeightForWidth") and w.hasHeightForWidth():
            return max(0, int(w.heightForWidth(width)))
        return max(0, int(w.sizeHint().height()))

    def _compute_desired_height(self, target_w: int, sg: QRect | None) -> int:
        _, _, min_h, max_h = self._size_bounds_for_screen(sg)
        content_w = max(180, target_w - 32)

        title_h = 28 if self._widget_shown(self._title_bar) else 0
        sent_h = max(30, self._height_for_width(self._text, content_w))
        trans_h = self._height_for_width(self._trans_label, content_w)
        toolbar_visible = any(
            self._widget_shown(b)
            for b in (
                self._trans_btn,
                self._furi_btn,
                self._watch_btn,
                self._prev_btn,
                self._next_btn,
                self._new_capture_btn,
                self._recapture_btn,
            )
        )
        toolbar_h = 34 if toolbar_visible else 0

        body_h = 0
        if self._widget_shown(self._body_scroll):
            chips_h = (
                max(0, int(self._chip_flow.heightForWidth(content_w)))
                if self._widget_shown(self._chip_host) and self._chip_flow.count() > 0
                else 0
            )
            panel_h = 0
            if self._widget_shown(self._panel):
                panel_inner_w = max(140, content_w - 30)
                lbl_heights = [
                    self._height_for_width(lbl, panel_inner_w)
                    for lbl in (self._d_title, self._d_kanji, self._d_llm)
                    if self._widget_shown(lbl)
                ]
                add_h = max(34, int(self._add_btn.sizeHint().height())) + 4
                gaps = len(lbl_heights) * 7
                calc_panel = 26 + sum(lbl_heights) + gaps + add_h
                panel_h = max(calc_panel, int(self._panel.sizeHint().height()))
            body_h = chips_h + panel_h + (8 if chips_h > 0 and panel_h > 0 else 0)

        grip_h = 16 if self._widget_shown(self._resize_grip) else 0
        visible_sections = sum(
            1 for h in (title_h, sent_h, trans_h, toolbar_h, body_h, grip_h) if h > 0
        )
        spacings = max(0, visible_sections - 1) * 8
        total_h = 16 + title_h + sent_h + trans_h + toolbar_h + body_h + grip_h + spacings + 10
        return max(min_h, min(total_h, max_h))

    def _relayout(self, recompute_width: bool = False):
        if self.isVisible() and self.width() > 0:
            anchor_pt = self.geometry().center()
        elif self._last_anchor_rect is not None:
            anchor_pt = self._last_anchor_rect.center()
        else:
            anchor_pt = None
        sg = self._screen_bounds_for_point(anchor_pt)
        if sg is None:
            self.layout().activate()
            self.adjustSize()
            return
        self._apply_size_bounds(sg)
        min_w, max_w, _, _ = self._size_bounds_for_screen(sg)
        if recompute_width:
            w = self._compute_auto_width(sg, self._last_anchor_rect, is_loading=self._is_loading)
        else:
            w = max(min_w, min(self.width(), max_w))
        h = self._compute_desired_height(w, sg)
        self.resize(w, h)
        self.layout().activate()
        self._clamp_to_screen()

    def _place(self, rect: QRect | None, is_loading: bool = False):
        anchor = rect if rect is not None else self._last_anchor_rect
        sg = self._screen_bounds_for_point(anchor.center() if anchor is not None else None)
        if sg is None:
            self.adjustSize()
            return
        self._apply_size_bounds(sg)
        w = self._compute_auto_width(sg, anchor, is_loading=is_loading)
        h = self._compute_desired_height(w, sg)
        self.resize(w, h)
        self.layout().activate()

        if anchor is not None:
            x = anchor.left()
            y = anchor.bottom() + 8
            if y + h > sg.y() + sg.height() - SCREEN_MARGIN:
                above_y = anchor.top() - h - 8
                if above_y >= sg.y() + SCREEN_MARGIN:
                    y = above_y
        else:
            x = sg.x() + (sg.width() - w) // 2
            y = sg.y() + (sg.height() - h) // 2

        min_x = sg.x() + SCREEN_MARGIN
        max_x = max(min_x, sg.x() + sg.width() - w - SCREEN_MARGIN)
        min_y = sg.y() + SCREEN_MARGIN
        max_y = max(min_y, sg.y() + sg.height() - h - SCREEN_MARGIN)
        x = max(min_x, min(x, max_x))
        y = max(min_y, min(y, max_y))
        self.move(x, y)

    def _clamp_to_screen(self):
        """상세 패널 확장 등으로 창 높이가 커졌을 때 화면 하단/우측 밖으로 나가지 않게 보정."""
        pos = self.pos()
        anchor_pt = self.geometry().center() if self.width() > 0 else pos
        sg = self._screen_bounds_for_point(anchor_pt)
        if sg is None:
            return
        min_w, max_w, min_h, max_h = self._size_bounds_for_screen(sg)
        w = max(min_w, min(self.width(), max_w))
        h = max(min_h, min(self.height(), max_h))
        if w != self.width() or h != self.height():
            self.resize(w, h)

        min_x = sg.x() + SCREEN_MARGIN
        max_x = max(min_x, sg.x() + sg.width() - w - SCREEN_MARGIN)
        min_y = sg.y() + SCREEN_MARGIN
        max_y = max(min_y, sg.y() + sg.height() - h - SCREEN_MARGIN)
        x = max(min_x, min(pos.x(), max_x))
        y = max(min_y, min(pos.y(), max_y))
        if x != pos.x() or y != pos.y():
            self.move(x, y)

    def reset_user_size(self) -> None:
        """사용자가 수동 조절한 폭을 초기화하고 현재 내용에 맞는 자동 폭으로 복원."""
        self._user_width = None
        if self.isVisible():
            self._place(self._last_anchor_rect, is_loading=self._is_loading)

    def _hit_test_edges(self, pos: QPoint) -> set[str]:
        edges: set[str] = set()
        if pos is None:
            return edges
        w, h = self.width(), self.height()
        x, y = pos.x(), pos.y()
        if x <= RESIZE_MARGIN:
            edges.add("left")
        elif x >= w - RESIZE_MARGIN:
            edges.add("right")
        if y <= RESIZE_MARGIN:
            edges.add("top")
        elif y >= h - RESIZE_MARGIN:
            edges.add("bottom")
        return edges

    @staticmethod
    def _cursor_for_edges(edges: set[str]):
        cs = getattr(Qt, "CursorShape", None)
        if cs is None or not edges:
            return None
        if edges in ({"left", "top"}, {"right", "bottom"}):
            return getattr(cs, "SizeFDiagCursor", None)
        if edges in ({"right", "top"}, {"left", "bottom"}):
            return getattr(cs, "SizeBDiagCursor", None)
        if "left" in edges or "right" in edges:
            return getattr(cs, "SizeHorCursor", None)
        if "top" in edges or "bottom" in edges:
            return getattr(cs, "SizeVerCursor", None)
        return None

    @staticmethod
    def _event_local_pos(e) -> QPoint:
        if hasattr(e, "position"):
            return e.position().toPoint()
        if hasattr(e, "pos"):
            return e.pos()
        return QPoint(0, 0)

    @staticmethod
    def _event_global_pos(e) -> QPoint:
        if hasattr(e, "globalPosition"):
            return e.globalPosition().toPoint()
        if hasattr(e, "globalPos"):
            return e.globalPos()
        return QPoint(0, 0)

    def _begin_move(self, global_pos: QPoint) -> None:
        self._resize_edges = set()
        self._drag_off = global_pos - self.frameGeometry().topLeft()

    def _update_move(self, global_pos: QPoint) -> None:
        if self._drag_off is not None:
            self.move(global_pos - self._drag_off)

    def _end_move(self) -> None:
        self._drag_off = None

    def _begin_resize(self, edges: set[str], e) -> None:
        self._resize_edges = set(edges)
        self._resize_start_global = self._event_global_pos(e)
        self._resize_start_geom = QRect(self.geometry())
        self._drag_off = None

    def _update_resize(self, e) -> None:
        if not self._resize_edges:
            return
        self._apply_resize_drag(self._event_global_pos(e))

    def _end_resize(self) -> None:
        self._resize_edges = set()
        self._resize_start_global = None
        self._resize_start_geom = None

    def _apply_resize_drag(self, global_pos: QPoint) -> None:
        if not self._resize_edges or self._resize_start_global is None or self._resize_start_geom is None:
            return
        sg_rect = self._resize_start_geom
        x0, y0, w0, h0 = sg_rect.x(), sg_rect.y(), sg_rect.width(), sg_rect.height()
        dx = global_pos.x() - self._resize_start_global.x()
        dy = global_pos.y() - self._resize_start_global.y()

        screen_geo = self._screen_bounds_for_point(sg_rect.center())
        min_w, max_w, min_h, max_h = self._size_bounds_for_screen(screen_geo)

        x, y, w, h = x0, y0, w0, h0
        if "right" in self._resize_edges:
            w = max(min_w, min(w0 + dx, max_w))
            if screen_geo is not None:
                w = max(min_w, min(w, screen_geo.x() + screen_geo.width() - SCREEN_MARGIN - x))
        elif "left" in self._resize_edges:
            right_edge = x0 + w0
            new_w = max(min_w, min(w0 - dx, max_w))
            x = right_edge - new_w
            if screen_geo is not None and x < screen_geo.x() + SCREEN_MARGIN:
                x = screen_geo.x() + SCREEN_MARGIN
                new_w = max(min_w, right_edge - x)
            w = new_w

        if "bottom" in self._resize_edges:
            h = max(min_h, min(h0 + dy, max_h))
            if screen_geo is not None:
                h = max(min_h, min(h, screen_geo.y() + screen_geo.height() - SCREEN_MARGIN - y))
        elif "top" in self._resize_edges:
            bottom_edge = y0 + h0
            new_h = max(min_h, min(h0 - dy, max_h))
            y = bottom_edge - new_h
            if screen_geo is not None and y < screen_geo.y() + SCREEN_MARGIN:
                y = screen_geo.y() + SCREEN_MARGIN
                new_h = max(min_h, bottom_edge - y)
            h = new_h

        self.setGeometry(x, y, w, h)
        if "left" in self._resize_edges or "right" in self._resize_edges:
            self._user_width = w

    def _update_hover_cursor(self, local_pos: QPoint) -> None:
        edges = self._hit_test_edges(local_pos)
        cur = self._cursor_for_edges(edges)
        if cur is not None:
            self.setCursor(cur)
        elif hasattr(self, "unsetCursor"):
            self.unsetCursor()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "_card", None) and not self._resize_edges and self._drag_off is None:
            ev_type_cls = getattr(QEvent, "Type", None)
            hover_move = getattr(ev_type_cls, "HoverMove", None)
            mouse_move = getattr(ev_type_cls, "MouseMove", None)
            if event is not None and hasattr(event, "type"):
                t = event.type()
                if t in (hover_move, mouse_move):
                    self._update_hover_cursor(self._event_local_pos(event))
        return False

    def hideEvent(self, e):
        self._controller.state.is_loading = False
        self._controller.state.stream_chips_sentence = ""
        self._sync_controller_state()
        self._end_resize()
        self._drag_off = None
        super().hideEvent(e)

    # ---------- 창 드래그 이동 & 리사이즈 & 키보드 단축키 ----------
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            local_pos = self._event_local_pos(e)
            edges = self._hit_test_edges(local_pos)
            if edges:
                self._begin_resize(edges, e)
            else:
                self._begin_move(self._event_global_pos(e))
            e.accept()

    def mouseMoveEvent(self, e):
        if self._resize_edges and (e.buttons() & Qt.MouseButton.LeftButton):
            self._update_resize(e)
            e.accept()
            return
        if self._drag_off is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            self._update_move(self._event_global_pos(e))
            e.accept()
            return
        self._update_hover_cursor(self._event_local_pos(e))

    def mouseReleaseEvent(self, e):
        self._end_resize()
        self._end_move()

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key.Key_Escape:
            self._on_close_clicked()
            return
        if self._is_loading:
            return
        # 숫자키 1~9로 단어 칩 바로 선택
        if Qt.Key.Key_1 <= k <= Qt.Key.Key_9:
            idx = int(k - Qt.Key.Key_1)
            if 0 <= idx < len(self._chips):
                self._on_chip_clicked(self._chips[idx]._m)
            return
        # 좌우 화살표로 단어 칩 이동
        if k == Qt.Key.Key_Right and self._chips:
            nxt = (self._selected_idx + 1) % len(self._chips)
            self._on_chip_clicked(self._chips[nxt]._m)
            return
        if k == Qt.Key.Key_Left and self._chips:
            prv = (self._selected_idx - 1) % len(self._chips) if self._selected_idx >= 0 else 0
            self._on_chip_clicked(self._chips[prv]._m)
            return
        # S 또는 Enter 키로 현재 선택 단어 단어장 저장
        if k in (Qt.Key.Key_S, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._widget_shown(self._panel) and self._widget_shown(self._add_btn) and self._add_btn.isEnabled():
                self._on_add_clicked()
            return
        # T 키로 문장 번역 요청
        if k == Qt.Key.Key_T:
            if self._widget_shown(self._trans_btn) and self._trans_btn.isEnabled():
                self._on_translate_clicked()
            return
        # F 키로 상단 원문 후리가나 토글
        if k == getattr(Qt.Key, "Key_F", 70):
            self.toggle_furigana()
            return
        # R 키로 직전 영역 재캡처
        if k == getattr(Qt.Key, "Key_R", 82):
            self._on_recapture_clicked()
            return
        # C 키로 새 영역 드래그 캡처
        if k == getattr(Qt.Key, "Key_C", 67):
            self._on_new_capture_clicked()
            return
        # W 키로 자동 감시 토글
        if k == getattr(Qt.Key, "Key_W", 87):
            if self._widget_shown(self._watch_btn):
                self.toggle_auto_watch()
            return
        # [ / ] 키로 최근 캡처 히스토리 이전/다음 탐색
        if k == getattr(Qt.Key, "Key_BracketLeft", 91):
            self.show_prev_history()
            return
        if k == getattr(Qt.Key, "Key_BracketRight", 93):
            self.show_next_history()
            return
