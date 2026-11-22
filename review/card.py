"""단어장 카드 위젯 및 사전식 정제 설명 포맷 파서.

모던 카드 레이아웃:
- 상단: 표제어(대형 볼드), 요미가나, JLPT 등급 배지, 품사 태그, 별표(★), SRS 복습 상태 배지
- 본문: 핵심 뜻, 문맥 뉘앙스, 한자 풀이 개별 라벨
- 하단: 원문 예문(단어 하이라이트), 수정(✎) 및 삭제(✕) 버튼
"""

from __future__ import annotations

import html
import re
import sqlite3
from datetime import date

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

JLPT_COLORS = {
    "N1": "#bb9af7",
    "N2": "#7aa2f7",
    "N3": "#73daca",
    "N4": "#e0af68",
    "N5": "#9aa5ce",
    "기타": "#565f89",
}


def get_jlpt_color(level: str | None) -> str:
    """JLPT 등급에 맞는 고유 색상 HEX 반환 (미분류/기타는 #565f89)."""
    if not level:
        return JLPT_COLORS["기타"]
    clean = str(level).strip().upper()
    return JLPT_COLORS.get(clean, JLPT_COLORS["기타"])


def parse_card_explanation(text: str | None) -> dict[str, str]:
    """정제된 사전식 설명 문자열을 분해해 dict로 반환.

    포맷 예시:
      [핵심] 배신, 배반
      [문맥] 동료를 사지에 버림
      [한자] 裏(속 리) · 切(끊을 절)

    태그가 없는 레거시/미정제 텍스트는 {"meaning": text.strip(), "nuance": "", "kanji": ""} 반환.
    """
    if not text:
        return {"meaning": "", "nuance": "", "kanji": ""}
    text_str = str(text).strip()
    if not text_str:
        return {"meaning": "", "nuance": "", "kanji": ""}

    tags = ["[핵심]", "[문맥]", "[한자]"]
    if not any(tag in text_str for tag in tags):
        return {"meaning": text_str, "nuance": "", "kanji": ""}

    result = {"meaning": "", "nuance": "", "kanji": ""}
    tag_map = {"핵심": "meaning", "문맥": "nuance", "한자": "kanji"}

    pattern = re.compile(r"\[(핵심|문맥|한자)\]\s*(.*?)(?=\[(?:핵심|문맥|한자)\]|\Z)", re.DOTALL)
    for tag_name, content in pattern.findall(text_str):
        key = tag_map.get(tag_name)
        if key:
            result[key] = content.strip()
    return result


def _get_val(row: sqlite3.Row | dict, key: str, default="") -> str:
    try:
        val = row[key]
        return "" if val is None else str(val)
    except (KeyError, IndexError):
        return default


def expand_context_targets(targets: list[str]) -> list[str]:
    """원형·표면형 우선 매칭 후, 미일치 시 한자+어미 어간(끝 1글자 제외) 후보를 추가."""
    ordered: list[str] = []
    for raw in targets:
        t = (raw or "").strip()
        if t and t not in ordered:
            ordered.append(t)
    for t in list(ordered):
        if (
            len(t) >= 2
            and ("\u4e00" <= t[0] <= "\u9fff" or "\u3400" <= t[0] <= "\u4dbf")
            and ("\u3041" <= t[-1] <= "\u3096")
        ):
            stem = t[:-1]
            if stem and stem not in ordered:
                ordered.append(stem)
    return ordered


def _highlight_context(context: str, targets: list[str]) -> str:
    if not context:
        return ""
    escaped = html.escape(context)
    for target in expand_context_targets(targets):
        esc_target = html.escape(target)
        if esc_target in escaped:
            highlighted = (
                f'<span style="color: #ff9e64; font-weight: bold; '
                f'background-color: rgba(255, 158, 100, 0.15); '
                f'padding: 1px 4px; border-radius: 3px;">{esc_target}</span>'
            )
            escaped = escaped.replace(esc_target, highlighted, 1)
            break
    return f'<span style="color: #9aa5ce; font-size: 12px; line-height: 1.4;">“{escaped}”</span>'


class WordCardWidget(QFrame):
    """모던 단어장 단일 카드 위젯."""

    star_clicked = Signal(int, bool)
    delete_clicked = Signal(int)
    edit_clicked = Signal(int)
    double_clicked = Signal(int)

    def __init__(self, row: sqlite3.Row | dict, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("word_card")
        if hasattr(self, "setFrameShape"):
            self.setFrameShape(getattr(getattr(QFrame, "Shape", None), "StyledPanel", 1))
        self.setStyleSheet(
            """
            QFrame#word_card {
                background-color: #1f2335;
                border: 1px solid #292e42;
                border-radius: 8px;
                padding: 10px;
            }
            QFrame#word_card:hover {
                border: 1px solid #3d59a1;
                background-color: #24283b;
            }
            """
        )

        self._row = row
        self.row = row
        try:
            self.row_id = int(row["id"])
        except (KeyError, IndexError, ValueError, TypeError):
            self.row_id = 0

        self._starred = bool(int(_get_val(row, "starred", "0") or "0"))

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        # ------------------------------------------------------------------
        # Header Row
        # ------------------------------------------------------------------
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)

        lemma = _get_val(self._row, "lemma")
        surface = _get_val(self._row, "surface")
        word_display = lemma or surface

        self.word_label = QLabel(word_display)
        self.word_label.setObjectName("card_word")
        self.word_label.setStyleSheet(
            "color: #c0caf5; font-size: 19px; font-weight: bold; font-family: 'Yu Gothic UI', 'Meiryo', sans-serif;"
        )
        header.addWidget(self.word_label)

        reading = _get_val(self._row, "reading")
        self.reading_label = QLabel(reading)
        self.reading_label.setObjectName("card_reading")
        self.reading_label.setStyleSheet("color: #7aa2f7; font-size: 13px; font-weight: 500;")
        header.addWidget(self.reading_label)

        jlpt_val = _get_val(self._row, "jlpt").strip().upper()
        jlpt_text = jlpt_val if jlpt_val else "기타"
        jlpt_color = get_jlpt_color(jlpt_text)
        text_color = "#1a1b26" if jlpt_text in ("N1", "N2", "N3", "N4", "N5") else "#ffffff"

        self.jlpt_badge = QLabel(jlpt_text)
        self.jlpt_badge.setObjectName("card_jlpt")
        self.jlpt_badge.setStyleSheet(
            f"background-color: {jlpt_color}; color: {text_color}; "
            "font-weight: bold; font-size: 11px; padding: 2px 6px; border-radius: 4px;"
        )
        header.addWidget(self.jlpt_badge)

        pos_val = _get_val(self._row, "pos")
        self.pos_badge = QLabel(pos_val)
        self.pos_badge.setObjectName("card_pos")
        self.pos_badge.setStyleSheet(
            "background-color: #24283b; color: #a9b1d6; font-size: 11px; "
            "padding: 2px 6px; border-radius: 4px; border: 1px solid #3b4261;"
        )
        if not pos_val:
            self.pos_badge.hide()
        header.addWidget(self.pos_badge)

        header.addStretch(1)

        # SRS Due status badge
        srs_due = _get_val(self._row, "srs_due")
        if not srs_due:
            srs_text = "신규"
            srs_style = (
                "background-color: #24283b; color: #7aa2f7; font-size: 11px; "
                "padding: 2px 6px; border-radius: 4px; border: 1px solid #3b4261;"
            )
        else:
            due_date = srs_due[:10]
            if due_date <= date.today().isoformat():
                srs_text = "복습 대기"
                srs_style = (
                    "background-color: #f7768e; color: #1a1b26; font-weight: bold; font-size: 11px; "
                    "padding: 2px 6px; border-radius: 4px;"
                )
            else:
                srs_text = due_date
                srs_style = (
                    "background-color: #24283b; color: #9ece6a; font-size: 11px; "
                    "padding: 2px 6px; border-radius: 4px; border: 1px solid #414868;"
                )

        self.srs_badge = QLabel(srs_text)
        self.srs_badge.setObjectName("card_srs")
        self.srs_badge.setStyleSheet(srs_style)
        header.addWidget(self.srs_badge)

        # Star Button
        self.star_button = QPushButton("★" if self._starred else "☆")
        self.star_button.setObjectName("card_star")
        self.star_button.setFlat(True)
        self.star_button.setCursor(Qt.CursorShape.PointingHandCursor if hasattr(Qt, "CursorShape") else 1)
        self.star_button.setStyleSheet(
            "background: transparent; border: none; font-size: 16px; color: #e0af68; padding: 0 4px;"
        )
        self.star_button.clicked.connect(self._on_star_clicked)
        header.addWidget(self.star_button)

        root.addLayout(header)

        # ------------------------------------------------------------------
        # Body: Meaning, Nuance, Kanji
        # ------------------------------------------------------------------
        raw_explanation = _get_val(self._row, "explanation") or _get_val(self._row, "gloss")
        self.parsed_explanation = parse_card_explanation(raw_explanation)

        self.meaning_label = QLabel(self.parsed_explanation["meaning"])
        self.meaning_label.setObjectName("card_meaning")
        self.meaning_label.setWordWrap(True)
        self.meaning_label.setStyleSheet("color: #73daca; font-size: 14px; font-weight: bold;")
        root.addWidget(self.meaning_label)

        self.nuance_label = QLabel(self.parsed_explanation["nuance"])
        self.nuance_label.setObjectName("card_nuance")
        self.nuance_label.setWordWrap(True)
        self.nuance_label.setStyleSheet("color: #7dcfff; font-size: 12px; font-style: italic;")
        if not self.parsed_explanation["nuance"]:
            self.nuance_label.hide()
        root.addWidget(self.nuance_label)

        self.kanji_label = QLabel(self.parsed_explanation["kanji"])
        self.kanji_label.setObjectName("card_kanji")
        self.kanji_label.setWordWrap(True)
        self.kanji_label.setStyleSheet("color: #e0af68; font-size: 12px;")
        if not self.parsed_explanation["kanji"]:
            self.kanji_label.hide()
        root.addWidget(self.kanji_label)

        # ------------------------------------------------------------------
        # Footer: Context Sentence & Action Buttons (✎, ✕)
        # ------------------------------------------------------------------
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(6)

        context_val = _get_val(self._row, "context")
        self.context_label = QLabel("")
        self.context_label.setObjectName("card_context")
        self.context_label.setWordWrap(True)
        if hasattr(Qt, "TextFormat"):
            self.context_label.setTextFormat(Qt.TextFormat.RichText)
        self.context_label.setText(_highlight_context(context_val, [surface, lemma]))
        if not context_val:
            self.context_label.hide()
        footer.addWidget(self.context_label, 1)

        self.edit_button = QPushButton("✎")
        self.edit_button.setObjectName("card_edit")
        self.edit_button.setFlat(True)
        self.edit_button.setToolTip("단어 수정")
        self.edit_button.setCursor(Qt.CursorShape.PointingHandCursor if hasattr(Qt, "CursorShape") else 1)
        self.edit_button.setStyleSheet(
            "background: transparent; border: 1px solid #3b4261; border-radius: 4px; "
            "color: #7aa2f7; font-size: 12px; padding: 2px 7px;"
        )
        self.edit_button.clicked.connect(self._on_edit_clicked)
        footer.addWidget(self.edit_button)

        self.delete_button = QPushButton("✕")
        self.delete_button.setObjectName("card_delete")
        self.delete_button.setFlat(True)
        self.delete_button.setToolTip("단어 삭제")
        self.delete_button.setCursor(Qt.CursorShape.PointingHandCursor if hasattr(Qt, "CursorShape") else 1)
        self.delete_button.setStyleSheet(
            "background: transparent; border: 1px solid #3b4261; border-radius: 4px; "
            "color: #f7768e; font-size: 12px; padding: 2px 7px;"
        )
        self.delete_button.clicked.connect(self._on_delete_clicked)
        footer.addWidget(self.delete_button)

        root.addLayout(footer)

    def _on_star_clicked(self, _checked: bool = False) -> None:
        self._starred = not self._starred
        self.star_button.setText("★" if self._starred else "☆")
        self.star_clicked.emit(self.row_id, self._starred)

    def _on_edit_clicked(self, _checked: bool = False) -> None:
        self.edit_clicked.emit(self.row_id)

    def _on_delete_clicked(self, _checked: bool = False) -> None:
        self.delete_clicked.emit(self.row_id)

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_clicked.emit(self.row_id)
        handler = getattr(super(), "mouseDoubleClickEvent", None)
        if callable(handler) and event is not None:
            handler(event)
