"""형태소 결과 오버레이 (PySide6).

반투명 always-on-top 카드:
- 상단: 인식 문장
- '문장 전체 번역' 버튼: 누르면 문장 전체 한국어 번역 표시 (LLM, 문장 단위 캐시)
- 칩 줄: 형태소마다 [읽기 / 표면형], hover = 기본형·품사·사전뜻
- 칩 클릭: 하단 상세 패널에 사전 뜻 + 한자 글자별(음/훈·한국어음·뜻) + LLM 한국어 설명.
  저장은 클릭만으론 안 되고, '＋ 단어장 추가' 버튼을 눌러야 userdata.db 에 들어간다.

LLM 호출은 네트워크라 별도 스레드 → 시그널로 GUI 갱신(프리징 방지).
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from review.store import Saved

_PUNCT_POS = {"補助記号", "記号", "空白"}

_STYLE = """
#card { background: rgba(28,30,38,240); border: 1px solid rgba(120,130,160,120); border-radius: 16px; }
#sentence { color:#e8eaf0; font-size:24px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#chip { background: rgba(52,56,70,230); border:1px solid rgba(120,130,160,90); border-radius:12px; }
#chip:hover { background: rgba(74,80,100,235); border:1px solid rgba(150,170,220,180); }
#chip[punct="true"] { background: rgba(40,42,52,150); }
#reading { color:#8fb6ff; font-size:18px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#surface { color:#ffffff; font-size:34px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#panel { background: rgba(20,22,28,238); border:1px solid rgba(90,100,130,110); border-radius:10px; }
#detailTitle { color:#ffffff; font-size:28px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#detailKanji { color:#ffd9a0; font-size:21px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#detailLlm { color:#b7f5c8; font-size:23px; font-family:'Malgun Gothic','Yu Gothic UI',sans-serif; }
#hint { color:#9aa0ad; font-size:15px; }
#addBtn { background: rgba(60,120,90,238); color:#eaffea; border:1px solid rgba(120,200,150,160); border-radius:9px; padding:9px 22px; font-size:18px; }
#addBtn:hover { background: rgba(74,150,110,245); }
#addBtn:disabled { background: rgba(50,55,65,170); color:#8a9aa0; border:1px solid rgba(90,100,120,90); }
#transBtn { background: rgba(46,72,110,235); color:#dbe9ff; border:1px solid rgba(120,150,210,150); border-radius:9px; padding:6px 16px; font-size:16px; }
#transBtn:hover { background: rgba(60,92,140,245); }
#transBtn:disabled { background: rgba(50,55,65,170); color:#8a9aa0; border:1px solid rgba(90,100,120,90); }
#transText { color:#cfe0ff; font-size:20px; font-family:'Malgun Gothic','Yu Gothic UI',sans-serif; }
"""


class _ClickableChip(QFrame):
    clicked = Signal(object)  # Morpheme 전달

    def __init__(self, morph):
        super().__init__()
        self._m = morph

    def mousePressEvent(self, e):
        self.clicked.emit(self._m)


class _LlmSignal(QObject):
    done = Signal(str, str, bool)  # (cache_key, text, ok)


class Overlay(QWidget):
    def __init__(self, dictionary=None, explainer=None, vocab=None):
        super().__init__()
        self._dict = dictionary
        self._explainer = explainer
        self._vocab = vocab
        self._sentence = ""
        self._llm_cache: dict[str, str] = {}
        self._trans_cache: dict[str, str] = {}      # 문장 전체 번역 (문장 → 한국어)
        self._active_key = ""
        self._current_saved: Saved | None = None  # 현재 패널에 표시된 단어(추가 후보)
        self._pending: dict[str, Saved] = {}       # 설명 대기 중인 추가 요청 (key -> Saved)
        self._drag_off = None                       # 창 드래그 이동용 오프셋

        self._llm_sig = _LlmSignal()
        self._llm_sig.done.connect(self._on_llm_done)
        self._trans_sig = _LlmSignal()
        self._trans_sig.done.connect(self._on_trans_done)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._max_w = 1500  # 폭 상한 (setFixedWidth 가 maximumWidth 를 덮으므로 상수로 보관)

        self._card = QFrame(self)
        self._card.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._card)

        v = QVBoxLayout(self._card)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)

        self._text = QLabel()
        self._text.setObjectName("sentence")
        self._text.setWordWrap(True)
        v.addWidget(self._text)

        # 문장 전체 한국어 번역 (버튼 눌러야 LLM 호출)
        trow = QHBoxLayout()
        trow.setContentsMargins(0, 0, 0, 0)
        self._trans_btn = QPushButton("문장 전체 번역")
        self._trans_btn.setObjectName("transBtn")
        self._trans_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._trans_btn.clicked.connect(self._on_translate_clicked)
        trow.addWidget(self._trans_btn)
        trow.addStretch()
        v.addLayout(trow)

        self._trans_label = QLabel()
        self._trans_label.setObjectName("transText")
        self._trans_label.setWordWrap(True)
        self._trans_label.hide()
        v.addWidget(self._trans_label)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setFixedHeight(116)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._chip_host = QWidget()
        self._chip_row = QHBoxLayout(self._chip_host)
        self._chip_row.setContentsMargins(2, 2, 2, 2)
        self._chip_row.setSpacing(8)
        self._chip_row.addStretch()
        self._scroll.setWidget(self._chip_host)
        v.addWidget(self._scroll)

        # 상세 패널 (클릭 전엔 숨김)
        self._panel = QFrame()
        self._panel.setObjectName("panel")
        pv = QVBoxLayout(self._panel)
        pv.setContentsMargins(14, 12, 14, 12)
        pv.setSpacing(8)
        self._d_title = QLabel(); self._d_title.setObjectName("detailTitle")
        self._d_kanji = QLabel(); self._d_kanji.setObjectName("detailKanji"); self._d_kanji.setWordWrap(True)
        self._d_llm = QLabel(); self._d_llm.setObjectName("detailLlm"); self._d_llm.setWordWrap(True)
        for w in (self._d_title, self._d_kanji, self._d_llm):
            pv.addWidget(w)
        # 직접 추가 버튼 (클릭만으론 저장 안 됨 — 명시적으로 추가)
        addrow = QHBoxLayout()
        addrow.setContentsMargins(0, 2, 0, 0)
        self._add_btn = QPushButton("＋ 단어장 추가")
        self._add_btn.setObjectName("addBtn")
        self._add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_btn.clicked.connect(self._on_add_clicked)
        self._add_status = QLabel("")
        self._add_status.setObjectName("hint")
        addrow.addWidget(self._add_btn)
        addrow.addWidget(self._add_status)
        addrow.addStretch()
        pv.addLayout(addrow)
        self._panel.hide()
        v.addWidget(self._panel)

        self.setStyleSheet(_STYLE)

    # ---------- 결과 표시 ----------
    def show_result(self, text, morphs, rect):
        self._sentence = text
        self._text.setText(text)
        self._panel.hide()
        self._trans_label.hide()
        self._trans_label.clear()
        self._trans_btn.setEnabled(True)
        self._trans_btn.setText("문장 전체 번역")
        while self._chip_row.count() > 1:
            item = self._chip_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        for m in morphs:
            self._chip_row.insertWidget(self._chip_row.count() - 1, self._make_chip(m))
        self._place(rect)
        self.show()
        self.raise_()
        self.activateWindow()

    def _make_chip(self, m) -> _ClickableChip:
        chip = _ClickableChip(m)
        chip.setObjectName("chip")
        chip.setCursor(Qt.CursorShape.PointingHandCursor)
        if m.pos in _PUNCT_POS:
            chip.setProperty("punct", "true")
        lay = QVBoxLayout(chip)
        lay.setContentsMargins(12, 7, 12, 7)
        lay.setSpacing(1)
        reading = QLabel(m.reading if m.reading and m.reading != m.surface else " ")
        reading.setObjectName("reading")
        reading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        surface = QLabel(m.surface)
        surface.setObjectName("surface")
        surface.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(reading)
        lay.addWidget(surface)

        chip.setToolTip(f"기본형: {m.lemma} · {m.pos}")
        chip.clicked.connect(self._on_chip_clicked)
        return chip

    # ---------- 칩 클릭 → 상세 + 저장 + LLM ----------
    def _on_chip_clicked(self, m):
        self._d_title.setText(
            f"{m.surface}　<span style='color:#8fb6ff'>{m.reading}</span>"
            f"　<span style='color:#9aa0ad;font-size:16px'>{m.lemma} · {m.pos}</span>"
        )
        self._d_kanji.setText(self._format_kanji(m.surface or m.lemma))
        self._d_kanji.setVisible(bool(self._d_kanji.text()))

        key = f"{m.lemma}|{self._sentence}"
        self._active_key = key

        # 추가 후보만 준비 — 저장은 사용자가 '＋ 단어장 추가' 누를 때만 (직접 선택).
        # 영어 뜻(gloss)은 저장 안 함 — 한국어 설명(explanation)만.
        self._current_saved = Saved(
            lemma=m.lemma, surface=m.surface, reading=m.reading, pos=m.pos,
            gloss="", explanation="", context=self._sentence,
        )
        has_vocab = self._vocab is not None
        self._add_btn.setEnabled(has_vocab)
        self._add_btn.setText("＋ 단어장 추가")
        self._add_status.setText("" if has_vocab else "(단어장 비활성)")

        # LLM 한국어 설명
        if key in self._llm_cache:
            self._d_llm.setText(self._llm_cache[key])
        elif self._explainer is None:
            self._d_llm.setText("한국어 설명: .env 에 GEMINI_API_KEY 넣으면 표시됨")
        else:
            self._d_llm.setText("한국어 설명: 불러오는 중…")
            threading.Thread(
                target=self._llm_worker, args=(key, m.lemma, self._sentence), daemon=True
            ).start()

        self._panel.show()
        self._relayout()

    def _format_kanji(self, text) -> str:
        if not self._dict:
            return ""
        lines = []
        for k in self._dict.kanji_breakdown(text):
            kor = "/".join(k["korean"]) if k["korean"] else ""
            on = "/".join(k["on"][:2]) if k["on"] else ""
            kun = "/".join(k["kun"][:2]) if k["kun"] else ""
            read = "   ".join(filter(None, [f"음 {kor}" if kor else "", f"音 {on}" if on else "", f"訓 {kun}" if kun else ""]))
            lines.append(f"{k['literal']}   {read}")
        return "\n".join(lines)

    def _llm_worker(self, key, word, sentence):
        try:
            txt = (self._explainer.explain(word, sentence) or "").strip()
            ok = bool(txt)
            if not ok:
                txt = "(빈 응답)"
        except Exception as e:  # noqa: BLE001
            txt, ok = f"(설명 실패: {e})", False
        self._llm_sig.done.emit(key, txt, ok)

    def _on_llm_done(self, key, text, ok):
        # 성공한 설명만 캐시 — 실패는 캐시 안 해야 복구 후 재시도 가능
        if ok:
            self._llm_cache[key] = text
        pending = self._pending.pop(key, None)
        if pending is not None and self._vocab is not None:
            if ok:
                pending.explanation = text
                self._commit_save(pending, announce=(key == self._active_key))
            elif key == self._active_key:
                # 설명 실패 → 에러 문구를 저장하지 않고 버튼 되살려 재시도 유도
                self._add_btn.setEnabled(True)
                self._add_btn.setText("＋ 단어장 추가")
                self._add_status.setText("설명 실패 — 다시 시도")
        if key == self._active_key:
            self._d_llm.setText(text)
            if ok and self._current_saved is not None:
                self._current_saved.explanation = text  # 추가 시 설명 포함되게
            self._relayout()

    # ---------- 문장 전체 번역 (단어 설명·단어장과 분리) ----------
    def _on_translate_clicked(self):
        sentence = self._sentence
        if not sentence:
            return
        if sentence in self._trans_cache:          # 캐시 있으면 즉시
            self._show_translation(self._trans_cache[sentence])
            return
        if self._explainer is None:
            self._show_translation("문장 번역: .env 에 GEMINI_API_KEY 넣으면 표시됨")
            return
        self._trans_btn.setEnabled(False)
        self._trans_btn.setText("번역 중…")
        self._show_translation("문장 번역: 불러오는 중…")
        threading.Thread(
            target=self._trans_worker, args=(sentence,), daemon=True
        ).start()

    def _trans_worker(self, sentence):
        try:
            txt = (self._explainer.translate(sentence) or "").strip()
            ok = bool(txt)
            if not ok:
                txt = "(빈 응답)"
        except Exception as e:  # noqa: BLE001
            txt, ok = f"(번역 실패: {e})", False
        self._trans_sig.done.emit(sentence, txt, ok)

    def _on_trans_done(self, sentence, text, ok):
        if ok:
            self._trans_cache[sentence] = text     # 성공만 캐시 — 실패는 재시도 가능
        if sentence == self._sentence:             # 그새 캡처 안 바뀌었을 때만 갱신
            self._show_translation(text)
            self._trans_btn.setEnabled(True)
            self._trans_btn.setText("문장 전체 번역")
            self._relayout()

    def _show_translation(self, text):
        self._trans_label.setText(text)
        self._trans_label.show()
        self._relayout()  # 숨김→표시로 늘어난 라벨에 맞춰 창 크기 갱신 (모든 호출경로 공통)

    def _on_add_clicked(self):
        if self._vocab is None or self._current_saved is None:
            return
        key = self._active_key
        cached = self._llm_cache.get(key)
        if cached:
            self._current_saved.explanation = cached
            self._commit_save(self._current_saved, announce=True)
        elif self._explainer is not None:
            # 설명 아직 안 옴 → LLM 끝나면 자동 저장
            self._pending[key] = self._current_saved
            self._add_btn.setEnabled(False)
            self._add_btn.setText("⏳ 설명 기다리는 중…")
            self._add_status.setText("")
        else:
            self._commit_save(self._current_saved, announce=True)  # LLM 없음 → 바로 저장

    def _commit_save(self, saved, announce):
        try:
            self._vocab.save(saved)
            if announce:
                self._add_btn.setText("✓ 추가됨")
                self._add_btn.setEnabled(False)
                self._add_status.setText(f"단어장 {self._vocab.count()}개")
        except Exception as e:  # noqa: BLE001
            self._add_status.setText(f"저장 실패: {e}")

    # ---------- 배치 ----------
    def _chips_width(self) -> int:
        """칩들의 sizeHint 폭 합 + 간격 + 여백 (스크롤영역 sizeHint 보다 정확)."""
        total = 0
        n = 0
        for i in range(self._chip_row.count()):
            w = self._chip_row.itemAt(i).widget()
            if w is not None:
                total += w.sizeHint().width()
                n += 1
        total += self._chip_row.spacing() * max(0, n - 1)
        m = self._chip_row.contentsMargins()
        return total + m.left() + m.right()

    def _relayout(self):
        self.adjustSize()

    def _place(self, rect):
        screen = QGuiApplication.screenAt(rect.center()) or QGuiApplication.primaryScreen()
        sg = screen.geometry()
        # 창 폭을 칩 내용에 맞춤 — 짧은 문장인데 가로 스크롤 생기던 문제 해결
        # (QScrollArea 안의 sizeHint 가 부정확해서 칩 폭을 직접 합산)
        need = self._chips_width() + 56  # 카드/스크롤 좌우 여백
        w = max(480, min(need, self._max_w, sg.width() - 40))
        self.setFixedWidth(w)
        self.adjustSize()
        x = rect.left()
        y = rect.bottom() + 8
        if y + self.height() > sg.bottom():
            y = max(sg.top(), rect.top() - self.height() - 8)
        x = max(sg.left(), min(x, sg.right() - self.width()))
        y = max(sg.top(), y)
        self.move(x, y)

    # ---------- 창 드래그 이동 (칩 외 배경/문장/여백에서) ----------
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
        if e.key() == Qt.Key.Key_Escape:
            self.hide()
