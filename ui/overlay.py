"""형태소 결과 오버레이 (PySide6).

반투명 always-on-top 카드에 인식 문장 + 형태소 칩(읽기 위 / 표면형 아래)을 띄운다.
칩 hover 시 기본형·품사 툴팁. (클릭→사전/LLM/단어장 저장은 Phase 2)
"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

# 기호류 품사 (옅게 표시)
_PUNCT_POS = {"補助記号", "記号", "空白"}

_STYLE = """
#card {
    background: rgba(28, 30, 38, 235);
    border: 1px solid rgba(120, 130, 160, 120);
    border-radius: 12px;
}
#sentence {
    color: #e8eaf0;
    font-size: 15px;
    font-family: 'Yu Gothic UI', 'Meiryo', sans-serif;
}
#chip {
    background: rgba(52, 56, 70, 230);
    border: 1px solid rgba(120, 130, 160, 90);
    border-radius: 8px;
}
#chip[punct="true"] { background: rgba(40, 42, 52, 160); }
#reading {
    color: #8fb6ff;
    font-size: 11px;
    font-family: 'Yu Gothic UI', 'Meiryo', sans-serif;
}
#surface {
    color: #ffffff;
    font-size: 20px;
    font-family: 'Yu Gothic UI', 'Meiryo', sans-serif;
}
"""


class Overlay(QWidget):
    def __init__(self):
        super().__init__()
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

        self.setStyleSheet(_STYLE)

    def show_result(self, text, morphs, rect):
        self._text.setText(text)
        # 기존 칩 제거 (맨 끝 stretch 1개는 남김)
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

    def _make_chip(self, m) -> QFrame:
        chip = QFrame()
        chip.setObjectName("chip")
        if m.pos in _PUNCT_POS:
            chip.setProperty("punct", "true")
        lay = QVBoxLayout(chip)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(0)

        reading = QLabel(m.reading if m.reading and m.reading != m.surface else " ")
        reading.setObjectName("reading")
        reading.setAlignment(Qt.AlignmentFlag.AlignCenter)

        surface = QLabel(m.surface)
        surface.setObjectName("surface")
        surface.setAlignment(Qt.AlignmentFlag.AlignCenter)

        lay.addWidget(reading)
        lay.addWidget(surface)
        chip.setToolTip(f"기본형: {m.lemma}\n품사: {m.pos}")
        return chip

    def _place(self, rect):
        screen = QGuiApplication.screenAt(rect.center()) or QGuiApplication.primaryScreen()
        sg = screen.geometry()
        self.adjustSize()
        x = rect.left()
        y = rect.bottom() + 8
        if y + self.height() > sg.bottom():
            y = rect.top() - self.height() - 8
        x = max(sg.left(), min(x, sg.right() - self.width()))
        y = max(sg.top(), y)
        self.move(x, y)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.hide()
