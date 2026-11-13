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
import threading

from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from morph.tokenizer import format_inline_furigana, merge_morphemes
from review.store import Saved

_PUNCT_POS = {"補助記号", "記号", "空白"}

_STYLE = """
#card { background: rgba(18,22,34,242); border: 1px solid rgba(100,140,240,110); border-radius: 16px; box-shadow: 0 8px 32px rgba(0,0,0,0.5); }
#sentence { color:#ffffff; font-size:22px; font-weight:600; font-family:'Yu Gothic UI','Meiryo',sans-serif; line-height: 1.6; }
#transText { color:#7dcfff; font-size:18px; font-weight:500; font-family:'Malgun Gothic','Yu Gothic UI',sans-serif; padding: 4px 0; }
#chip { background: rgba(30,36,56,220); border:1px solid rgba(122,162,247,95); border-radius:10px; }
#chip:hover { background: rgba(45,55,85,238); border:1px solid rgba(140,185,255,190); }
#chip[selected="true"] { background: rgba(45,60,95,245); border:1.5px solid rgba(122,162,247,240); }
#chip[saved="true"] { border:1px solid rgba(235,190,90,185); }
#reading { color:#8fb6ff; font-size:14px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#surface { color:#ffffff; font-size:25px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#panel { background: rgba(13,16,26,242); border:1px solid rgba(122,162,247,75); border-radius:12px; }
#detailTitle { color:#ffffff; font-size:23px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#detailKanji { color:#ffd9a0; font-size:17px; font-family:'Malgun Gothic','Yu Gothic UI','Meiryo',sans-serif; }
#detailLlm { color:#9ece6a; font-size:19px; font-family:'Malgun Gothic','Yu Gothic UI',sans-serif; line-height: 1.4; }
#hint { color:#9aa5ce; font-size:13px; font-family:'Malgun Gothic',sans-serif; }
#addBtn { background: rgba(52,115,84,238); color:#eaffea; border:1px solid rgba(115,195,145,165); border-radius:8px; padding:7px 18px; font-size:16px; font-family:'Malgun Gothic',sans-serif; }
#addBtn:hover { background: rgba(66,142,104,245); }
#addBtn:disabled { background: rgba(48,53,64,175); color:#8a9aa0; border:1px solid rgba(85,95,115,90); }
#transBtn { background: rgba(44,68,106,235); color:#dbe9ff; border:1px solid rgba(115,145,205,150); border-radius:8px; padding:5px 14px; font-size:15px; font-family:'Malgun Gothic',sans-serif; }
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

    def naturalWidth(self) -> int:
        """한 줄에 모두 배치했을 때 필요한 총 너비."""
        if not self._items:
            return 0
        total = sum(item.sizeHint().width() for item in self._items)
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
            sz = item.sizeHint()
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


class _LlmSignal(QObject):
    done = Signal(str, str, bool)  # (cache_key, text, ok)


class _RefineDoneSignal(QObject):
    done = Signal(str, str, str)  # (lemma, jlpt, formatted_explanation)


class Overlay(QWidget):
    cancelled = Signal()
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
        self._history: list[dict] = []              # 최근 캡처 히스토리 (최대 10개)
        self._history_idx: int = -1
        self._max_history: int = 10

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
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._max_w = 1180  # 줄바꿈이 되므로 한눈에 들어오는 적정 최대 폭

        self._card = QFrame(self)
        self._card.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._card)

        v = QVBoxLayout(self._card)
        v.setContentsMargins(18, 15, 18, 15)
        v.setSpacing(10)

        # 1) 상단 일본어 원문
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
        trow.addWidget(self._recapture_btn)
        v.addLayout(trow)

        # 3) 중단 단어 칩 영역 (자동 줄바꿈 FlowLayout)
        self._chip_host = QWidget()
        self._chip_host.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self._chip_flow = _FlowLayout(self._chip_host, h_spacing=8, v_spacing=8)
        self._chip_flow.setContentsMargins(2, 2, 2, 2)
        v.addWidget(self._chip_host)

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
        v.addWidget(self._panel)

        self._is_loading: bool = False
        self._cancelled: bool = False
        self._inflight_keys: set[str] = set()
        self._refining_lemmas: set[str] = set()
        self.setStyleSheet(_STYLE)

    # ---------- 로딩 및 결과 표시 ----------
    def show_loading(self, rect: QRect) -> None:
        """캡처 완료 직후(0.1s) 캡처 위치에 로딩 오버레이 창을 즉시 표시."""
        self._is_loading = True
        self._cancelled = False
        self._last_anchor_rect = rect
        self._text.setText("<span style='color:#7aa2f7;font-size:18px;'>⚡ <b>인식 및 번역 중…</b></span>")
        self._trans_label.clear()
        self._trans_label.hide()
        self._trans_btn.hide()
        self._furi_btn.hide()
        self._recapture_btn.hide()
        self._prev_btn.hide()
        self._next_btn.hide()
        self._panel.hide()
        self._chip_host.hide()
        self._place(rect)
        self.show()
        self.raise_()
        self.activateWindow()

    def show_partial_translation(self, sentence: str, translation: str, rect: QRect) -> None:
        """스트리밍 응답 중 원문과 한국어 번역문이 생성되는 즉시 선행 표시."""
        if self._cancelled or not self._is_loading:
            return
        if sentence:
            self._text.setText(html.escape(sentence).replace("\n", "<br>"))
        if translation:
            self._trans_label.setText(translation)
            self._trans_label.show()
        self._relayout()

    def show_result(
        self,
        text: str,
        morphs: list,
        rect: QRect,
        translation: str = "",
        _from_history: bool = False,
    ):
        if self._cancelled and not _from_history:
            self._is_loading = False
            self._cancelled = False
            return
        self._is_loading = False
        self._cancelled = False
        self._sentence = text
        self._current_morphs = list(morphs)
        self._last_anchor_rect = rect

        if not _from_history and text.strip():
            entry = {
                "text": text,
                "morphs": list(morphs),
                "rect": rect,
                "translation": translation,
            }
            if self._history and self._history[-1]["text"] == text:
                self._history[-1] = entry
            else:
                self._history.append(entry)
                if len(self._history) > self._max_history:
                    self._history = self._history[-self._max_history :]
            self._history_idx = len(self._history) - 1

        self._render_sentence_text()
        self._panel.hide()
        self._current_saved = None
        self._active_key = ""
        self._selected_idx = -1
        self._chip_host.show()
        self._furi_btn.show()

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
        _single_char_particles = {"の", "が", "は", "を", "に", "で", "と", "も", "へ", "か", "や"}
        display_morphs = [
            m for m in morphs
            if not getattr(m, "is_punct", False)
            and getattr(m, "pos", "") not in _PUNCT_POS
            and not (len(getattr(m, "surface", "")) == 1 and (getattr(m, "pos", "") == "助詞" or getattr(m, "pos", "").startswith("助詞") or getattr(m, "surface", "") in _single_char_particles))
        ]
        if not display_morphs:
            display_morphs = list(morphs)

        for m in display_morphs:
            # 원샷 분석에서 넘어온 단어별 한국어 설명이 있으면 캐시에 즉시 적재 (클릭 대기시간 0초)
            pre_meaning = getattr(m, "meaning", "")
            if pre_meaning:
                self._llm_cache[f"{m.lemma}|{text}"] = pre_meaning
            is_saved = bool(m.lemma and m.lemma in saved_lemmas)
            chip = self._make_chip(m, is_saved=is_saved)
            self._chips.append(chip)
            self._chip_flow.addWidget(chip)

        self._place(rect)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def _make_chip(self, m, is_saved: bool = False) -> _ClickableChip:
        chip = _ClickableChip(m)
        chip.setObjectName("chip")
        chip.setCursor(Qt.CursorShape.PointingHandCursor)
        if is_saved:
            chip.setProperty("saved", "true")
        lay = QVBoxLayout(chip)
        lay.setContentsMargins(11, 6, 11, 6)
        lay.setSpacing(1)
        reading_txt = m.reading if (m.reading and m.reading != m.surface and m.reading != "*") else " "
        reading = QLabel(reading_txt)
        reading.setObjectName("reading")
        reading.setAlignment(Qt.AlignmentFlag.AlignCenter)

        surf_txt = f"★ {m.surface}" if is_saved else m.surface
        surface = QLabel(surf_txt)
        surface.setObjectName("surface")
        surface.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chip._surface_label = surface
        lay.addWidget(reading)
        lay.addWidget(surface)

        tip_parts = [f"기본형: {m.lemma}"]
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
        self._show_furigana = not self._show_furigana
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
        self._auto_watch = (not self._auto_watch) if enabled is None else bool(enabled)
        self._watch_btn.setChecked(self._auto_watch)
        self.auto_watch_toggled.emit(self._auto_watch)
        return self._auto_watch

    # ---------- 칩 클릭 → 상세 + 저장 + LLM ----------
    def _on_chip_clicked(self, m):
        self._highlight_selected_chip(m)
        self._open_detail_for_morph(m)

    def _open_detail_for_morph(self, m):

        # HTML 특수문자(<, >, &) 이스케이프로 렌더링 깨짐 방지
        esc_surf = html.escape(m.surface or "")
        esc_read = html.escape(m.reading or "") if m.reading != "*" else ""
        esc_lemma = html.escape(m.lemma or "")
        esc_pos = html.escape(m.pos or "")
        meta = " · ".join(filter(None, [esc_lemma, esc_pos]))

        self._d_title.setText(
            f"{esc_surf}　<span style='color:#8fb6ff'>{esc_read}</span>"
            f"　<span style='color:#9aa0ad;font-size:16px'>{meta}</span>"
        )
        kanji_text = self._format_kanji(m.surface or m.lemma)
        self._d_kanji.setText(kanji_text)
        self._d_kanji.setVisible(bool(kanji_text))

        key = f"{m.lemma}|{self._sentence}"
        self._active_key = key

        # 오프라인 사전 뜻 조회 (JMdict 보조)
        dict_gloss = ""
        if self._dict is not None and hasattr(self._dict, "lookup_word"):
            dict_gloss = self._dict.lookup_word(m.lemma, m.surface)

        cached_meaning = self._llm_cache.get(key) or getattr(m, "meaning", "")
        if not cached_meaning and self._explainer is not None:
            fn = getattr(self._explainer, "get_cached_explanation", None)
            if fn is not None:
                cached_meaning = fn(m.lemma, self._sentence) or fn(m.surface, self._sentence) or ""
        if cached_meaning:
            self._llm_cache[key] = cached_meaning

        self._current_saved = Saved(
            lemma=m.lemma,
            surface=m.surface,
            reading=m.reading if m.reading != "*" else "",
            pos=m.pos,
            gloss=dict_gloss,
            explanation=cached_meaning,
            context=self._sentence,
            jlpt=getattr(m, "jlpt", "") or "",
        )
        has_vocab = self._vocab is not None
        already_saved = False
        if has_vocab and hasattr(self._vocab, "has_lemma"):
            try:
                already_saved = self._vocab.has_lemma(m.lemma)
            except Exception:
                already_saved = False

        self._add_btn.setEnabled(has_vocab)
        self._add_btn.setText("＋ 단어장 갱신 (S)" if already_saved else "＋ 단어장 추가 (S)")
        self._add_status.setText(
            "이미 단어장에 등록된 단어입니다" if already_saved else ("" if has_vocab else "(단어장 비활성)")
        )

        # 한국어 설명 표시 (캐시/원샷 결과가 있으면 0초 즉시 표시!)
        if cached_meaning:
            if dict_gloss and dict_gloss not in cached_meaning:
                self._d_llm.setText(f"{cached_meaning}\n[사전] {dict_gloss}")
            else:
                self._d_llm.setText(cached_meaning)
        elif self._explainer is None:
            if dict_gloss:
                self._d_llm.setText(f"[사전] {dict_gloss}\n(한국어 문맥 설명은 .env 에 API 키 설정 시 표시)")
            else:
                self._d_llm.setText("한국어 설명: .env 에 GEMINI_API_KEY 또는 OPENAI_API_KEY 를 넣으면 표시됨")
        else:
            prefix = f"[사전] {dict_gloss}\n" if dict_gloss else ""
            self._d_llm.setText(f"{prefix}⏳ 문맥 설명 생성 중… (완료 시 즉시 갱신)")
            if key not in self._inflight_keys:
                self._inflight_keys.add(key)
                threading.Thread(
                    target=self._llm_worker, args=(key, m.lemma, self._sentence), daemon=True
                ).start()

        self._panel.show()
        self._relayout()

    def _format_kanji(self, text: str) -> str:
        """KANJIDIC2 한자 분해: 한국어 음 + 음독 + 훈독 + 한자 뜻(meanings)."""
        if not self._dict:
            return ""
        lines = []
        for k in self._dict.kanji_breakdown(text):
            kor = "/".join(k.get("korean") or [])
            on = "/".join((k.get("on") or [])[:2])
            kun = "/".join((k.get("kun") or [])[:2])
            meanings = ", ".join((k.get("meanings") or [])[:3])
            parts = filter(
                None,
                [
                    f"음 {kor}" if kor else "",
                    f"音 {on}" if on else "",
                    f"訓 {kun}" if kun else "",
                    f"뜻 {meanings}" if meanings else "",
                ],
            )
            lines.append(f"{k['literal']}   " + "  ·  ".join(parts))
        return "\n".join(lines)

    def _llm_worker(self, key: str, word: str, sentence: str):
        try:
            txt = (self._explainer.explain(word, sentence) or "").strip()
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
            self._d_llm.setText(text)
            if ok and self._current_saved is not None:
                self._current_saved.explanation = text
            self._relayout()

    def update_prefetched_explanations(self, sentence: str, explanations: dict[str, str]) -> None:
        """백그라운드 프리페치가 완료되었을 때 캐시 적재 및 현재 열려있는 칩의 설명 실시간 갱신."""
        if not explanations:
            return
        for word, exp in explanations.items():
            if exp:
                key = f"{word}|{sentence}"
                self._llm_cache[key] = exp
                pending = self._pending.pop(key, None)
                if pending is not None and self._vocab is not None:
                    pending.explanation = exp
                    self._commit_save(pending, announce=(key == self._active_key))
        # 현재 선택된 단어가 이 문장의 단어이고 설명 패널이 열려 있으면 즉시 갱신
        if self._sentence == sentence and self._active_key in self._llm_cache:
            val = self._llm_cache[self._active_key]
            if val and self._panel.isVisible():
                dict_gloss = ""
                if self._current_saved and self._current_saved.gloss:
                    dict_gloss = self._current_saved.gloss
                if dict_gloss and dict_gloss not in val:
                    self._d_llm.setText(f"{val}\n[사전] {dict_gloss}")
                else:
                    self._d_llm.setText(val)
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
        cached = self._llm_cache.get(key) or self._current_saved.explanation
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
            # 방금 저장된 단어 칩도 즉시 ★ 배지로 갱신
            for chip in self._chips:
                if chip._m.lemma == saved.lemma:
                    chip.setProperty("saved", "true")
                    if hasattr(chip, "_surface_label"):
                        chip._surface_label.setText(f"★ {chip._m.surface}")
                    chip.style().unpolish(chip)
                    chip.style().polish(chip)
            if announce:
                self._add_btn.setText("✓ 추가됨")
                self._add_btn.setEnabled(False)
                self._add_status.setText(f"단어장 {self._vocab.count()}개")
            self._maybe_auto_refine_saved(saved)
        except Exception as e:  # noqa: BLE001
            self._add_status.setText(f"저장 실패: {e}")

    def _maybe_auto_refine_saved(self, saved: Saved) -> None:
        """저장 직후 단어가 미정제 상태이면 백그라운드로 즉시 JLPT·구조화 해설 정제."""
        if self._explainer is None or not hasattr(self._explainer, "refine_words_batch"):
            return
        lemma = (getattr(saved, "lemma", "") or "").strip()
        if not lemma or lemma in self._refining_lemmas:
            return
        exp = getattr(saved, "explanation", "") or ""
        jlpt = (getattr(saved, "jlpt", "") or "").strip()
        is_structured = any(tag in exp for tag in ("[핵심]", "[문맥]", "[한자]"))
        if is_structured and jlpt:
            return
        self._refining_lemmas.add(lemma)
        context = getattr(saved, "context", "") or ""
        threading.Thread(
            target=self._auto_refine_worker,
            args=(lemma, context),
            daemon=True,
        ).start()

    def _auto_refine_worker(self, lemma: str, context: str) -> None:
        try:
            res_dict = self._explainer.refine_words_batch([(lemma, context)])
            if not isinstance(res_dict, dict):
                return
            entry = res_dict.get(lemma)
            if entry is None:
                return
            formatted = getattr(entry, "formatted_explanation", "")
            if not isinstance(formatted, str) or not formatted.strip():
                return
            jlpt = str(getattr(entry, "jlpt", "") or "").strip().upper() or "기타"
            if self._vocab is not None and hasattr(self._vocab, "update_refined_by_lemma"):
                self._vocab.update_refined_by_lemma(lemma, jlpt, formatted)
            self._refine_sig.done.emit(lemma, jlpt, formatted.strip())
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._refining_lemmas.discard(lemma)

    def _on_auto_refine_done(self, lemma: str, jlpt: str, formatted: str) -> None:
        if self._sentence:
            self._llm_cache[f"{lemma}|{self._sentence}"] = formatted
        if (
            self._current_saved is not None
            and self._current_saved.lemma == lemma
        ):
            self._current_saved.explanation = formatted
            self._current_saved.jlpt = jlpt
            if self._panel.isVisible():
                dict_gloss = self._current_saved.gloss or ""
                if dict_gloss and dict_gloss not in formatted:
                    self._d_llm.setText(f"{formatted}\n[사전] {dict_gloss}")
                else:
                    self._d_llm.setText(formatted)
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
        if not self._history:
            return False
        self._history_idx = len(self._history) - 1
        entry = self._history[self._history_idx]
        self.show_result(
            entry["text"],
            entry["morphs"],
            entry["rect"],
            translation=entry.get("translation", ""),
            _from_history=True,
        )
        return True

    def show_prev_history(self) -> bool:
        if self._history_idx <= 0 or not self._history:
            return False
        self._history_idx -= 1
        entry = self._history[self._history_idx]
        self.show_result(
            entry["text"],
            entry["morphs"],
            entry["rect"],
            translation=entry.get("translation", ""),
            _from_history=True,
        )
        return True

    def show_next_history(self) -> bool:
        if not self._history or self._history_idx >= len(self._history) - 1:
            return False
        self._history_idx += 1
        entry = self._history[self._history_idx]
        self.show_result(
            entry["text"],
            entry["morphs"],
            entry["rect"],
            translation=entry.get("translation", ""),
            _from_history=True,
        )
        return True

    def _on_recapture_clicked(self) -> None:
        if self._is_loading or self._last_anchor_rect is None:
            return
        self.recapture_requested.emit(self._last_anchor_rect)

    # ---------- 배치 및 화면 경계 보정 ----------
    def _relayout(self):
        self.layout().activate()
        self.adjustSize()
        self._clamp_to_screen()

    def _place(self, rect: QRect):
        screen = QGuiApplication.screenAt(rect.center()) or QGuiApplication.primaryScreen()
        if screen is None:
            self.adjustSize()
            return
        sg = screen.availableGeometry()
        need = self._chip_flow.naturalWidth() + 56
        w = max(500, min(need, self._max_w, sg.width() - 32))
        self.setFixedWidth(w)
        self.layout().activate()
        self.adjustSize()

        x = rect.left()
        y = rect.bottom() + 8
        if y + self.height() > sg.bottom():
            y = max(sg.top() + 8, rect.top() - self.height() - 8)
        x = max(sg.left() + 8, min(x, sg.right() - self.width() - 8))
        y = max(sg.top() + 8, min(y, sg.bottom() - self.height() - 8))
        self.move(x, y)

    def _clamp_to_screen(self):
        """상세 패널 확장 등으로 창 높이가 커졌을 때 화면 하단/우측 밖으로 나가지 않게 보정."""
        pos = self.pos()
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        sg = screen.availableGeometry()
        x = max(sg.left() + 8, min(pos.x(), sg.right() - self.width() - 8))
        y = max(sg.top() + 8, min(pos.y(), sg.bottom() - self.height() - 8))
        if x != pos.x() or y != pos.y():
            self.move(x, y)

    def hideEvent(self, e):
        self._is_loading = False
        super().hideEvent(e)

    # ---------- 창 드래그 이동 & 키보드 단축키 ----------
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag_off = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if self._drag_off is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            self.move(e.globalPosition().toPoint() - self._drag_off)
            e.accept()

    def mouseReleaseEvent(self, e):
        self._drag_off = None

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key.Key_Escape:
            was_loading = self._is_loading
            if self._is_loading:
                self._cancelled = True
                self._is_loading = False
            self.hide()
            if was_loading:
                self.cancelled.emit()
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
            if self._add_btn.isVisible() and self._add_btn.isEnabled():
                self._on_add_clicked()
            return
        # T 키로 문장 번역 요청
        if k == Qt.Key.Key_T:
            if self._trans_btn.isVisible() and self._trans_btn.isEnabled():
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
        # W 키로 자동 감시 토글
        if k == getattr(Qt.Key, "Key_W", 87):
            self.toggle_auto_watch()
            return
        # [ / ] 키로 최근 캡처 히스토리 이전/다음 탐색
        if k == getattr(Qt.Key, "Key_BracketLeft", 91):
            self.show_prev_history()
            return
        if k == getattr(Qt.Key, "Key_BracketRight", 93):
            self.show_next_history()
            return
