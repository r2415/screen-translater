"""형태소 결과 오버레이 (PySide6).

반투명 always-on-top 카드:
- 상단: 인식 문장
- 칩 줄: 형태소마다 [읽기 / 표면형], hover = 기본형·품사·사전뜻
- 칩 클릭: 하단 상세 패널에 사전 뜻 + 한자 글자별(음/훈·한국어음·뜻) + LLM 한국어 설명,
  동시에 단어장(userdata.db)에 자동 저장.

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
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from review.store import Saved

_PUNCT_POS = {"補助記号", "記号", "空白"}

_STYLE = """
#card { background: rgba(28,30,38,238); border: 1px solid rgba(120,130,160,120); border-radius: 12px; }
#sentence { color:#e8eaf0; font-size:15px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#chip { background: rgba(52,56,70,230); border:1px solid rgba(120,130,160,90); border-radius:8px; }
#chip:hover { background: rgba(74,80,100,235); border:1px solid rgba(150,170,220,170); }
#chip[punct="true"] { background: rgba(40,42,52,150); }
#reading { color:#8fb6ff; font-size:11px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#surface { color:#ffffff; font-size:20px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#panel { background: rgba(20,22,28,235); border:1px solid rgba(90,100,130,110); border-radius:8px; }
#detailTitle { color:#ffffff; font-size:16px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#detailGloss { color:#cfe0ff; font-size:13px; }
#detailKanji { color:#ffd9a0; font-size:13px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#detailLlm { color:#b7f5c8; font-size:14px; }
#hint { color:#9aa0ad; font-size:12px; }
"""


class _ClickableChip(QFrame):
    clicked = Signal(object)  # Morpheme 전달

    def __init__(self, morph):
        super().__init__()
        self._m = morph

    def mousePressEvent(self, e):
        self.clicked.emit(self._m)


class _LlmSignal(QObject):
    done = Signal(str, str)  # (cache_key, text)


class Overlay(QWidget):
    def __init__(self, dictionary=None, explainer=None, vocab=None):
        super().__init__()
        self._dict = dictionary
        self._explainer = explainer
        self._vocab = vocab
        self._sentence = ""
        self._llm_cache: dict[str, str] = {}
        self._saved_by_key: dict[str, Saved] = {}
        self._active_key = ""

        self._llm_sig = _LlmSignal()
        self._llm_sig.done.connect(self._on_llm_done)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMaximumWidth(1100)

        self._card = QFrame(self)
        self._card.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._card)

        v = QVBoxLayout(self._card)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)

        self._text = QLabel()
        self._text.setObjectName("sentence")
        self._text.setWordWrap(True)
        v.addWidget(self._text)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setFixedHeight(84)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._chip_host = QWidget()
        self._chip_row = QHBoxLayout(self._chip_host)
        self._chip_row.setContentsMargins(2, 2, 2, 2)
        self._chip_row.setSpacing(6)
        self._chip_row.addStretch()
        self._scroll.setWidget(self._chip_host)
        v.addWidget(self._scroll)

        # 상세 패널 (클릭 전엔 숨김)
        self._panel = QFrame()
        self._panel.setObjectName("panel")
        pv = QVBoxLayout(self._panel)
        pv.setContentsMargins(10, 8, 10, 8)
        pv.setSpacing(4)
        self._d_title = QLabel(); self._d_title.setObjectName("detailTitle")
        self._d_gloss = QLabel(); self._d_gloss.setObjectName("detailGloss"); self._d_gloss.setWordWrap(True)
        self._d_kanji = QLabel(); self._d_kanji.setObjectName("detailKanji"); self._d_kanji.setWordWrap(True)
        self._d_llm = QLabel(); self._d_llm.setObjectName("detailLlm"); self._d_llm.setWordWrap(True)
        for w in (self._d_title, self._d_gloss, self._d_kanji, self._d_llm):
            pv.addWidget(w)
        self._panel.hide()
        v.addWidget(self._panel)

        self.setStyleSheet(_STYLE)

    # ---------- 결과 표시 ----------
    def show_result(self, text, morphs, rect):
        self._sentence = text
        self._text.setText(text)
        self._panel.hide()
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
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(0)
        reading = QLabel(m.reading if m.reading and m.reading != m.surface else " ")
        reading.setObjectName("reading")
        reading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        surface = QLabel(m.surface)
        surface.setObjectName("surface")
        surface.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(reading)
        lay.addWidget(surface)

        gloss = self._dict.word_gloss(m.lemma) if self._dict else ""
        tip = f"기본형: {m.lemma}\n품사: {m.pos}"
        if gloss:
            tip += f"\n뜻: {gloss}"
        chip.setToolTip(tip)
        chip.clicked.connect(self._on_chip_clicked)
        return chip

    # ---------- 칩 클릭 → 상세 + 저장 + LLM ----------
    def _on_chip_clicked(self, m):
        gloss = self._dict.word_gloss(m.lemma) if self._dict else ""
        self._d_title.setText(
            f"{m.surface}　<span style='color:#8fb6ff'>{m.reading}</span>"
            f"　<span style='color:#9aa0ad;font-size:12px'>{m.lemma} · {m.pos}</span>"
        )
        self._d_gloss.setText(f"뜻: {gloss}" if gloss else "뜻: (사전에 없음)")
        self._d_gloss.setVisible(self._dict is not None)
        self._d_kanji.setText(self._format_kanji(m.surface or m.lemma))
        self._d_kanji.setVisible(bool(self._d_kanji.text()))

        key = f"{m.lemma}|{self._sentence}"
        self._active_key = key

        # 단어장 자동 저장 (설명은 나중에 LLM 결과로 보충)
        saved = Saved(
            lemma=m.lemma, surface=m.surface, reading=m.reading, pos=m.pos,
            gloss=gloss, explanation="", context=self._sentence,
        )
        self._saved_by_key[key] = saved
        if self._vocab is not None:
            try:
                self._vocab.save(saved)
            except Exception:
                pass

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
            mean = ", ".join(k["meanings"][:2]) if k["meanings"] else ""
            read = " · ".join(filter(None, [f"음 {kor}" if kor else "", f"音 {on}" if on else "", f"訓 {kun}" if kun else ""]))
            lines.append(f"{k['literal']}  {read}  — {mean}")
        return "\n".join(lines)

    def _llm_worker(self, key, word, sentence):
        try:
            txt = self._explainer.explain(word, sentence)
        except Exception as e:  # noqa: BLE001
            txt = f"(설명 실패: {e})"
        self._llm_sig.done.emit(key, txt or "(빈 응답)")

    def _on_llm_done(self, key, text):
        self._llm_cache[key] = text
        saved = self._saved_by_key.get(key)
        if saved is not None and self._vocab is not None:
            saved.explanation = text
            try:
                self._vocab.save(saved)  # UPSERT → explanation 보충
            except Exception:
                pass
        if key == self._active_key:
            self._d_llm.setText(text)
            self._relayout()

    # ---------- 배치 ----------
    def _relayout(self):
        self.adjustSize()

    def _place(self, rect):
        screen = QGuiApplication.screenAt(rect.center()) or QGuiApplication.primaryScreen()
        sg = screen.geometry()
        self.adjustSize()
        x = rect.left()
        y = rect.bottom() + 8
        if y + self.height() > sg.bottom():
            y = max(sg.top(), rect.top() - self.height() - 8)
        x = max(sg.left(), min(x, sg.right() - self.width()))
        y = max(sg.top(), y)
        self.move(x, y)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.hide()
