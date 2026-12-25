"""단어장 리뷰 및 관리 창 (PySide6).

개선 사항:
1. 카드 리스트 뷰: 표(QTableWidget) 대신 스크롤 영역(QScrollArea) 내 모던 카드(WordCardWidget) 목록 표시.
2. JLPT 탭 필터: 전체, N1, N2, N3, N4, N5, 기타 탭으로 필터링.
3. 단어 수정 대화상자: WordEditDialog를 통한 읽기, 설명, 예문 편집.
4. 검색 대상 확장 및 ★ 중요 단어 토글 필터 유지.
"""

from __future__ import annotations

import sqlite3
import threading
from collections import deque

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from llm.backend import ResponseTruncatedError, _is_auth_error
from review.card import WordCardWidget
from review.study import ReviewSession
from review.supabase_sync import SupabaseSyncManager, SyncResult

JLPT_TABS = ["전체", "N1", "N2", "N3", "N4", "N5", "기타"]
PAGE_SIZE = 50


def _get_row_val(row: sqlite3.Row | dict, key: str, default: str = "") -> str:
    try:
        val = row[key]
        return "" if val is None else str(val)
    except (KeyError, IndexError, TypeError):
        return default


def _refine_row_key(row: sqlite3.Row | dict) -> tuple[str, str, str, str]:
    return (
        _get_row_val(row, "id"),
        _get_row_val(row, "lemma"),
        _get_row_val(row, "first_seen"),
        _get_row_val(row, "reset_at"),
    )


class WordEditDialog(QDialog):
    """단어 정보(읽기, 한국어 설명, 예문) 수정 대화상자."""

    def __init__(self, vocab, row: sqlite3.Row | dict, parent: QWidget | None = None):
        super().__init__(parent)
        self._vocab = vocab
        self._row = row
        try:
            self.row_id = int(row["id"])
        except (KeyError, IndexError, TypeError, ValueError):
            self.row_id = 0

        self.setWindowTitle("단어 정보 수정")
        self.resize(520, 480)
        self.setStyleSheet(
            """
            QDialog {
                background-color: #1a1b26;
                color: #c0caf5;
            }
            QLabel {
                color: #a9b1d6;
                font-size: 13px;
                font-weight: bold;
            }
            QLineEdit, QTextEdit {
                background-color: #24283b;
                border: 1px solid #414868;
                border-radius: 6px;
                color: #c0caf5;
                padding: 7px;
                font-size: 15px;
            }
            QLineEdit:focus, QTextEdit:focus {
                border: 1px solid #7aa2f7;
            }
            QPushButton {
                background-color: #24283b;
                border: 1px solid #414868;
                border-radius: 6px;
                color: #c0caf5;
                padding: 6px 14px;
                font-size: 13px;
            }
            QPushButton:hover {
                background-color: #2f354f;
                border-color: #7aa2f7;
            }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        # 표제어 표시
        lemma = _get_row_val(row, "lemma")
        surface = _get_row_val(row, "surface")
        word = surface or lemma
        if lemma and lemma != word:
            word_str = f"{word} ({lemma})"
        else:
            word_str = word

        word_label = QLabel(f"단어: {word_str}")
        word_label.setStyleSheet("color: #edf2ff; font-size: 20px; font-weight: bold;")
        root.addWidget(word_label)

        # 읽기 (요미가나)
        root.addWidget(QLabel("읽기 (요미가나)"))
        self._reading_edit = QLineEdit()
        self._reading_edit.setPlaceholderText("예: たべる, うらぎり")
        self._reading_edit.setText(_get_row_val(row, "reading"))
        root.addWidget(self._reading_edit)

        # 한국어 설명
        root.addWidget(QLabel("한국어 설명 ([핵심] / [문맥] / [한자] 구조 권장)"))
        self._explanation_edit = QTextEdit()
        self._explanation_edit.setPlaceholderText(
            "[핵심] 뜻\n[문맥] 뉘앙스/상황\n[한자] 한자 풀이"
        )
        manual = _get_row_val(row, "manual_edited") == "1"
        exp_val = _get_row_val(row, "explanation")
        if not manual and not exp_val:
            exp_val = _get_row_val(row, "gloss")
        self._explanation_edit.setPlainText(exp_val)
        self._initial_explanation = self._explanation_edit.toPlainText().strip()
        root.addWidget(self._explanation_edit, 1)

        self._btn_allow_ai_refine = None
        if manual:
            self._btn_allow_ai_refine = QPushButton("이 설명의 AI 정제 허용")
            self._btn_allow_ai_refine.setCheckable(True)
            self._btn_allow_ai_refine.setStyleSheet("QPushButton:checked { background-color: #414868; }")
            self._btn_allow_ai_refine.setToolTip("저장 후 AI 정제가 이 설명을 바꿀 수 있습니다.")
            root.addWidget(self._btn_allow_ai_refine)

        # 예문
        root.addWidget(QLabel("예문"))
        self._context_edit = QTextEdit()
        self._context_edit.setPlaceholderText("예문 문장을 입력하세요")
        self._context_edit.setPlainText(_get_row_val(row, "context"))
        if hasattr(self._context_edit, "setFixedHeight"):
            self._context_edit.setFixedHeight(75)
        root.addWidget(self._context_edit)

        # 버튼 (취소, 저장)
        btn_layout = QHBoxLayout()
        btn_layout.addStretch(1)

        self._btn_cancel = QPushButton("취소")
        self._btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(self._btn_cancel)

        self._btn_save = QPushButton("저장")
        self._btn_save.setStyleSheet(
            "background-color: #7aa2f7; color: #1a1b26; font-weight: bold; border: none; border-radius: 6px; padding: 6px 16px;"
        )
        self._btn_save.clicked.connect(self._on_save)
        btn_layout.addWidget(self._btn_save)

        root.addLayout(btn_layout)

    def _on_save(self) -> None:
        reading = self._reading_edit.text().strip()
        explanation = self._explanation_edit.toPlainText().strip()
        context = self._context_edit.toPlainText().strip()
        if hasattr(self._vocab, "update_word"):
            refine_options = {}
            if self._btn_allow_ai_refine and self._btn_allow_ai_refine.isChecked():
                refine_options["allow_ai_refine"] = True
            explanation_changed = explanation != self._initial_explanation
            self._vocab.update_word(
                self.row_id,
                reading=reading,
                explanation=explanation if explanation_changed or refine_options else None,
                context=context,
                **refine_options,
            )
        self.accept()


class _RefineSignal(QObject):
    """비동기 단어 정제 진행 상태 시그널."""

    progress = Signal(int, int)
    finished = Signal(int)


class ReviewWindow(QWidget):
    """모던 카드 리스트 뷰 및 JLPT 필터를 갖춘 단어장 창."""

    _anki_sync_finished = Signal(str)
    _supabase_sync_finished = Signal(str, bool)

    def __init__(self, vocab, explainer=None, sync_manager: SupabaseSyncManager | None = None):
        super().__init__()
        self._vocab = vocab
        self._explainer = explainer
        self._sync_manager = sync_manager
        self._anki_sync_finished.connect(self._on_anki_sync_finished)
        self._supabase_sync_finished.connect(self._on_supabase_sync_finished)
        self._is_refining = False
        self._cancel_refine = False
        self._refine_thread: threading.Thread | None = None
        self._failed_refine_rows: set[tuple[str, str, str, str]] = set()
        self._auto_refine_blocked_by_auth = False
        self._last_refine_error: str = ""
        self._refine_signals = _RefineSignal()
        self._refine_signals.progress.connect(self._on_refine_progress)
        self._refine_signals.finished.connect(self._on_refine_finished)

        self._session = None  # 복습 세션 창 참조 (GC 방지)
        self._loading = False
        self._jlpt_filter: str | None = None
        self._card_widgets: list[WordCardWidget] = []
        self._filtered_rows: list = []
        self._rendered_count: int = 0
        self._jlpt_buttons: dict[str, QPushButton] = {}
        self._search_timer = None
        try:
            from PySide6.QtCore import QTimer

            if callable(QTimer):
                self._search_timer = QTimer(self)
                self._search_timer.setSingleShot(True)
                self._search_timer.setInterval(150)
                self._search_timer.timeout.connect(self.reload)
        except Exception:  # noqa: BLE001
            self._search_timer = None

        self.setWindowTitle("단어장 (카드 뷰)")
        self.resize(1000, 680)
        self.setStyleSheet(
            """
            QWidget {
                background-color: #1a1b26;
                color: #c0caf5;
            }
            QLineEdit {
                background-color: #24283b;
                border: 1px solid #3b4261;
                border-radius: 6px;
                color: #c0caf5;
                padding: 6px 10px;
                font-size: 14px;
                placeholder-text-color: #acb8d5;
            }
            QLineEdit:focus {
                border-color: #7aa2f7;
            }
            QPushButton {
                background-color: #24283b;
                border: 1px solid #3b4261;
                border-radius: 6px;
                color: #c0caf5;
                padding: 6px 12px;
                font-size: 13px;
            }
            QPushButton:hover {
                background-color: #2f354f;
                border-color: #7aa2f7;
            }
            QPushButton:checked {
                background-color: #3d59a1;
                color: #ffffff;
                border-color: #7aa2f7;
                font-weight: bold;
            }
            QLabel {
                color: #a9b1d6;
                font-size: 13px;
            }
            QPushButton:focus { border-color: #9abaff; }
            QScrollBar:vertical { width: 9px; background: transparent; }
            QScrollBar::handle:vertical { background: #485678; border-radius: 4px; min-height: 28px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
            QProgressBar {
                background-color: #24283b;
                border: 1px solid #3b4261;
                border-radius: 6px;
                text-align: center;
                color: #c0caf5;
                font-size: 11px;
                min-height: 18px;
                max-height: 18px;
            }
            QProgressBar::chunk {
                background-color: #7aa2f7;
                border-radius: 5px;
            }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        # 단어장 요약 및 주요 작업
        top1 = QHBoxLayout()
        top1.setSpacing(8)

        self._btn_study = QPushButton("복습 시작")
        self._btn_study.setStyleSheet(
            "QPushButton { background: #91b5ff; color: #10182b; font-weight: bold; padding: 7px 18px; }"
            "QPushButton:hover { background: #b0ccff; }"
        )
        self._btn_study.clicked.connect(self._open_study)

        self._search = QLineEdit()
        self._search.setPlaceholderText("단어, 읽기, 뜻, 예문 검색")
        if hasattr(self._search, "setClearButtonEnabled"):
            self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._on_search)

        self._btn_star_filter = QPushButton("★ 중요만")
        self._btn_star_filter.setCheckable(True)
        self._btn_star_filter.toggled.connect(lambda _checked: self.reload())

        self._btn_refine = QPushButton("AI 일괄 정제")
        self._btn_refine.clicked.connect(self._on_btn_refine_clicked)

        self._count = QLabel("")
        btn_refresh = QPushButton("새로고침")
        btn_refresh.clicked.connect(self.reload)
        btn_csv = QPushButton("CSV 내보내기")
        btn_csv.clicked.connect(self._export_csv)
        btn_anki = QPushButton("Anki 내보내기")
        btn_anki.clicked.connect(self._export_anki)
        self._btn_ankiconnect = QPushButton("AnkiConnect 동기화")
        self._btn_ankiconnect.clicked.connect(self._sync_ankiconnect)
        self._btn_supabase_sync = QPushButton("Supabase 동기화")
        self._btn_supabase_sync.clicked.connect(self._sync_supabase)

        title = QLabel("단어장")
        title.setStyleSheet("color: #edf2ff; font-size: 23px; font-weight: bold;")
        top1.addWidget(title)
        top1.addWidget(self._count)
        top1.addStretch(1)
        top1.addWidget(btn_refresh)
        top1.addWidget(self._btn_refine)
        top1.addWidget(self._btn_study)
        root.addLayout(top1)

        tools = QHBoxLayout()
        tools.setSpacing(8)
        tools.addWidget(btn_csv)
        tools.addWidget(btn_anki)
        tools.addStretch(1)
        tools.addWidget(self._btn_ankiconnect)
        tools.addWidget(self._btn_supabase_sync)

        # 정제 진행률 바 영역 (진행 시에만 표시)
        refine_bar_layout = QHBoxLayout()
        refine_bar_layout.setContentsMargins(0, 0, 0, 0)
        refine_bar_layout.setSpacing(8)

        self._refine_bar = QProgressBar()
        self._refine_bar.hide()
        self._refine_status = QLabel("")
        self._refine_status.setStyleSheet("color: #7aa2f7; font-size: 12px;")
        self._refine_status.hide()

        refine_bar_layout.addWidget(self._refine_bar, 1)
        refine_bar_layout.addWidget(self._refine_status)
        root.addLayout(refine_bar_layout)

        # 상단 바 2행: JLPT 필터 탭 바
        top2 = QHBoxLayout()
        top2.setSpacing(6)

        top2.addWidget(self._search, 1)
        top2.addWidget(self._btn_star_filter)
        top2.addWidget(QLabel("   JLPT  "))

        for tab in JLPT_TABS:
            btn = QPushButton(tab)
            btn.setCheckable(True)
            if tab == "전체":
                btn.setChecked(True)
            btn.clicked.connect(lambda _checked=False, t=tab: self._set_jlpt_filter(t))
            self._jlpt_buttons[tab] = btn
            top2.addWidget(btn)


        root.addLayout(top2)

        # 카드 리스트 스크롤 영역
        self._scroll_area = QScrollArea()
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setStyleSheet("QScrollArea { border: none; background-color: #1a1b26; }")

        self._scroll_widget = QWidget()
        self._scroll_widget.setObjectName("cardList")
        self._scroll_widget.setStyleSheet("#cardList { background-color: #1a1b26; }")
        self._cards_layout = QVBoxLayout(self._scroll_widget)
        self._cards_layout.setContentsMargins(2, 6, 2, 6)
        self._cards_layout.setSpacing(8)
        if hasattr(Qt, "AlignmentFlag") and hasattr(Qt.AlignmentFlag, "AlignTop"):
            self._cards_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self._scroll_area.setWidget(self._scroll_widget)
        root.addWidget(self._scroll_area, 1)
        self._empty = QLabel("")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setStyleSheet("color: #b6c4e3; font-size: 15px;")
        self._empty.hide()
        root.addWidget(self._empty, 1)

        self._btn_load_more = QPushButton("더 보기")
        self._btn_load_more.clicked.connect(lambda _checked=False: self.load_more_cards())
        self._btn_load_more.hide()
        root.addWidget(self._btn_load_more)
        root.addLayout(tools)

    # ---------- 데이터 로드 및 필터 ----------
    def _set_jlpt_filter(self, val: str | None) -> None:
        """JLPT 등급 필터 설정 및 카드 목록 갱신."""
        if val in (None, "", "전체"):
            self._jlpt_filter = None
            active_key = "전체"
        else:
            val_clean = str(val).strip()
            val_upper = val_clean.upper()
            self._jlpt_filter = val_upper if val_upper in JLPT_TABS else val_clean
            active_key = self._jlpt_filter

        for key, btn in self._jlpt_buttons.items():
            btn.setChecked(key == active_key)

        self.reload()

    def _make_card_widget(self, r) -> WordCardWidget:
        card = WordCardWidget(r)
        card.star_clicked.connect(lambda rid, val: self._toggle_star(rid, val))
        card.delete_clicked.connect(lambda rid: self._delete(rid))
        card.edit_clicked.connect(lambda rid: self._open_edit_dialog(rid))
        card.double_clicked.connect(lambda rid: self._open_edit_dialog(rid))
        return card

    def reload(self) -> None:
        self._loading = True
        try:
            q = self._search.text().strip()
            starred_only = self._btn_star_filter.isChecked()
            jlpt_filter = self._jlpt_filter

            try:
                if q:
                    rows = self._vocab.search(q, starred_only=starred_only, jlpt_filter=jlpt_filter)
                else:
                    rows = self._vocab.all(starred_only=starred_only, jlpt_filter=jlpt_filter)
            except TypeError:
                if q:
                    rows = self._vocab.search(q, starred_only=starred_only)
                else:
                    rows = self._vocab.all(starred_only=starred_only)

            # 기존 카드 위젯 제거
            for card in self._card_widgets:
                card.setParent(None)
                if hasattr(card, "deleteLater"):
                    card.deleteLater()
            self._card_widgets.clear()
            self._filtered_rows = list(rows)
            self._rendered_count = 0

            self.load_more_cards(PAGE_SIZE)
            self._update_counts_and_due(len(self._filtered_rows))
        finally:
            self._loading = False

    def load_more_cards(self, batch_size: int | None = None) -> int:
        """대용량 단어장에서 카드 위젯을 배치(PAGE_SIZE) 단위로 지연 렌더링."""
        step = PAGE_SIZE if batch_size is None else max(1, int(batch_size))
        total = len(self._filtered_rows)
        if self._rendered_count >= total:
            self._btn_load_more.hide()
            return 0
        end = min(total, self._rendered_count + step)
        added = 0
        for r in self._filtered_rows[self._rendered_count : end]:
            card = self._make_card_widget(r)
            self._cards_layout.addWidget(card)
            self._card_widgets.append(card)
            added += 1
        self._rendered_count = end
        remaining = total - self._rendered_count
        if remaining > 0:
            self._btn_load_more.setText(f"더 보기 ({remaining}개 남음)")
            self._btn_load_more.show()
        else:
            self._btn_load_more.hide()
        return added

    def _row_matches_current_filter(self, row) -> bool:
        if self._btn_star_filter.isChecked() and not bool(row["starred"]):
            return False
        jlpt_filter = self._jlpt_filter
        if jlpt_filter and jlpt_filter != "전체":
            jlpt_val = (_get_row_val(row, "jlpt") or "").strip().upper()
            if jlpt_filter == "기타":
                if jlpt_val and jlpt_val in ("N1", "N2", "N3", "N4", "N5"):
                    return False
            elif jlpt_val != jlpt_filter.upper():
                return False
        q = self._search.text().strip().lower()
        if q:
            haystack = " ".join(
                _get_row_val(row, col)
                for col in ("lemma", "surface", "reading", "gloss", "explanation", "context")
            ).lower()
            if q not in haystack:
                return False
        return True

    def _update_card_widget_in_place(self, row_id: int) -> bool:
        """단건 수정 후 전체 reload() 없이 해당 카드 위젯만 인플레이스 교체."""
        row = None
        if hasattr(self._vocab, "get_by_id"):
            row = self._vocab.get_by_id(row_id)
        elif hasattr(self._vocab, "conn"):
            with getattr(self._vocab, "_lock", threading.RLock()):
                row = self._vocab.conn.execute(
                    "SELECT * FROM saved_words WHERE id = ?", (row_id,)
                ).fetchone()
        if row is None or not self._row_matches_current_filter(row):
            self._remove_card_widget(row_id)
            self._update_counts_and_due()
            return False

        for idx, old_card in enumerate(self._card_widgets):
            if getattr(old_card, "row_id", None) == row_id:
                new_card = self._make_card_widget(row)
                old_card.setParent(None)
                if hasattr(old_card, "deleteLater"):
                    old_card.deleteLater()
                self._card_widgets[idx] = new_card
                if hasattr(self._cards_layout, "insertWidget"):
                    self._cards_layout.insertWidget(idx, new_card)
                else:
                    self._cards_layout.addWidget(new_card)
                for r_idx, existing in enumerate(self._filtered_rows):
                    try:
                        if int(existing["id"]) == row_id:
                            self._filtered_rows[r_idx] = row
                            break
                    except (KeyError, IndexError, TypeError, ValueError):
                        continue
                self._update_counts_and_due()
                return True
        return False

    def _update_load_more_button(self) -> None:
        remaining = max(0, len(self._filtered_rows) - self._rendered_count)
        if remaining > 0:
            self._btn_load_more.setText(f"더 보기 ({remaining}개 남음)")
            self._btn_load_more.show()
        else:
            self._btn_load_more.hide()

    def _update_counts_and_due(self, shown_count: int | None = None) -> None:
        q = self._search.text().strip()
        starred_only = self._btn_star_filter.isChecked()
        jlpt_filter = self._jlpt_filter
        if shown_count is None:
            shown = len(self._filtered_rows) if self._filtered_rows else len(self._card_widgets)
        else:
            shown = shown_count
        total = self._vocab.count()
        has_filter = bool(q or starred_only or (jlpt_filter and jlpt_filter != "전체"))
        self._scroll_area.setVisible(bool(shown))
        self._empty.setVisible(not shown)
        if not shown:
            self._empty.setText(
                "<b>조건에 맞는 단어가 없습니다</b><br><br>검색어나 중요 표시, JLPT 등급을 확인하세요."
                if has_filter else
                "<b>아직 저장한 단어가 없습니다</b><br><br>번역창에서 단어를 선택하고 S 키로 저장하세요."
            )
        if has_filter:
            self._count.setText(f"{shown}개 (필터) / 총 {total}개")
        else:
            self._count.setText(f"총 {shown}개")

        due = self._vocab.due_count()
        self._btn_study.setText(f"복습 시작 ({due})" if due else "복습 시작")

    def _on_search(self, _text: str) -> None:
        has_app = hasattr(QApplication, "instance") and QApplication.instance() is not None
        if self._search_timer is not None and has_app:
            self._search_timer.start()
        else:
            self.reload()

    # ---------- 동작 및 이벤트 ----------
    def _open_edit_dialog(self, row_id: int) -> None:
        """단어 편집 다이얼로그 호출."""
        row = None
        for card in self._card_widgets:
            if getattr(card, "row_id", None) == row_id:
                row = card._row
                break
        if row is None and hasattr(self._vocab, "conn"):
            with getattr(self._vocab, "_lock", threading.RLock()):
                row = self._vocab.conn.execute(
                    "SELECT * FROM saved_words WHERE id = ?", (row_id,)
                ).fetchone()

        if not row:
            return

        dlg = WordEditDialog(self._vocab, row, self)
        res = dlg.exec()
        accepted = getattr(
            getattr(QDialog, "DialogCode", None), "Accepted", getattr(QDialog, "Accepted", 1)
        )
        if (res == accepted or res == 1) and not self._update_card_widget_in_place(row_id):
            self.reload()

    def _on_study_closed(self) -> None:
        self._session = None
        self.reload()

    def _open_study(self) -> None:
        if self._session is not None and getattr(self._session, "isVisible", lambda: False)():
            if hasattr(self._session, "showNormal"):
                self._session.showNormal()
            self._session.raise_()
            self._session.activateWindow()
            return
        self._session = ReviewSession(self._vocab)
        self._session.closed.connect(self._on_study_closed)
        self._session.show()
        self._session.raise_()
        self._session.activateWindow()

    def _remove_card_widget(self, row_id: int) -> None:
        removed_rendered = False
        for idx, card in enumerate(self._card_widgets):
            if getattr(card, "row_id", None) == row_id:
                self._card_widgets.pop(idx)
                card.setParent(None)
                if hasattr(card, "deleteLater"):
                    card.deleteLater()
                removed_rendered = True
                break
        for idx, r in enumerate(self._filtered_rows):
            try:
                if int(r["id"]) == row_id:
                    self._filtered_rows.pop(idx)
                    break
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        if removed_rendered:
            self._rendered_count = max(0, self._rendered_count - 1)
        self._update_load_more_button()

    def _toggle_star(self, row_id: int, value: bool) -> None:
        self._vocab.set_star(row_id, value)
        if self._btn_star_filter.isChecked() and not value:
            self._remove_card_widget(row_id)
            self._update_counts_and_due()
            return
        for card in self._card_widgets:
            if getattr(card, "row_id", None) == row_id:
                card._starred = bool(value)
                card.star_button.setText("★" if value else "☆")
                break

    def _delete(self, row_id: int) -> None:
        self._vocab.delete(row_id)
        self._remove_card_widget(row_id)
        self._update_counts_and_due()

    def _export_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "CSV로 내보내기", "vocab.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            n = self._vocab.export_csv(path)
            self._count.setText(f"총 {self._vocab.count()}개 · {n}개 내보냄 → {path}")
        except Exception as e:  # noqa: BLE001
            self._count.setText(f"CSV 내보내기 실패: {e}")

    def _export_anki(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Anki TSV로 내보내기", "vocab_anki.tsv", "TSV (*.tsv);;Text (*.txt)"
        )
        if not path:
            return
        if hasattr(self._vocab, "export_anki_tsv"):
            try:
                n = self._vocab.export_anki_tsv(path)
                self._count.setText(f"총 {self._vocab.count()}개 · Anki {n}개 내보냄 → {path}")
            except Exception as e:  # noqa: BLE001
                self._count.setText(f"Anki 내보내기 실패: {e}")

    def _sync_ankiconnect(self) -> None:
        if not self._btn_ankiconnect.isEnabled() or not hasattr(self._vocab, "sync_ankiconnect"):
            return
        self._btn_ankiconnect.setEnabled(False)
        self._count.setText("AnkiConnect 동기화 중…")
        try:
            threading.Thread(target=self._run_anki_sync, daemon=True).start()
        except RuntimeError as e:
            self._on_anki_sync_finished(f"AnkiConnect 동기화 실패: {e}")

    def _run_anki_sync(self) -> None:
        try:
            res = self._vocab.sync_ankiconnect()
            status = (
                f"총 {self._vocab.count()}개 · AnkiConnect 추가 {res['added']} / 갱신 {res['updated']}"
            )
        except Exception as e:  # noqa: BLE001
            status = f"AnkiConnect 연결 실패: {e}"
        self._anki_sync_finished.emit(status)

    def _on_anki_sync_finished(self, status: str) -> None:
        self._count.setText(status)
        self._btn_ankiconnect.setEnabled(True)

    def _sync_supabase(self) -> None:
        if self._sync_manager is None:
            self._count.setText(".env에서 Supabase URL, 키, 이메일, 비밀번호 및 활성화 설정을 확인하세요.")
            return
        if not self._btn_supabase_sync.isEnabled():
            return
        self._btn_supabase_sync.setEnabled(False)
        self._count.setText("Supabase 동기화 중…")
        if not self._sync_manager.sync_async(on_done=self._emit_supabase_sync_result):
            self._on_supabase_sync_finished("Supabase 동기화를 시작할 수 없습니다.", False)

    def _emit_supabase_sync_result(self, result: SyncResult) -> None:
        if result.ok:
            status = f"Supabase 받기 {result.pulled} / 보내기 {result.pushed}"
        else:
            status = f"Supabase 동기화 실패: {result.error}"
        self._supabase_sync_finished.emit(status, result.ok or result.pulled > 0)

    def _on_supabase_sync_finished(self, status: str, should_reload: bool) -> None:
        if should_reload:
            self.reload()
        self._count.setText(status)
        self._btn_supabase_sync.setEnabled(True)

    def keyPressEvent(self, e) -> None:
        if e is not None and hasattr(e, "key") and e.key() == Qt.Key.Key_Escape:
            self.hide()

    # ---------- 비동기 AI 정제 파이프라인 ----------
    def _pending_unrefined_words(self, *, include_failed: bool = True) -> list:
        if not hasattr(self._vocab, "get_unrefined_words"):
            return []
        rows = list(self._vocab.get_unrefined_words(limit=0))
        if include_failed or not self._failed_refine_rows:
            return rows
        return [row for row in rows if _refine_row_key(row) not in self._failed_refine_rows]

    def has_unrefined_words(self, *, include_failed: bool = True) -> bool:
        """미정제 단어가 존재하는지 확인."""
        if include_failed and hasattr(self._vocab, "get_unrefined_words"):
            return len(self._vocab.get_unrefined_words(limit=1)) > 0
        return len(self._pending_unrefined_words(include_failed=include_failed)) > 0

    def is_refining(self) -> bool:
        """현재 AI 정제 작업이 진행 중인지 여부."""
        return self._is_refining

    def start_auto_refine(self, *, include_failed: bool = True) -> None:
        """미정제 단어 백그라운드 AI 정제 시작."""
        if self._explainer is None:
            return
        if self._is_refining:
            return
        if not include_failed and self._auto_refine_blocked_by_auth:
            return
        targets = self._pending_unrefined_words(include_failed=include_failed)
        total = len(targets)
        if total == 0:
            return

        self._is_refining = True
        self._cancel_refine = False
        self._last_refine_error = ""
        self._btn_refine.setText("정지")

        self._refine_bar.setRange(0, total)
        self._refine_bar.setValue(0)
        self._refine_bar.setFormat(f"%v/{total} (%p%)")
        self._refine_bar.show()
        self._refine_status.setText(f"0/{total} 정제 중…")
        self._refine_status.show()

        def _worker() -> None:
            refined_count = 0
            try:
                all_unrefined = targets
                tot = len(all_unrefined)
                chunk_size = 10
                pending_chunks: deque[list] = deque(
                    all_unrefined[i : i + chunk_size] for i in range(0, tot, chunk_size)
                )
                processed = 0

                while pending_chunks:
                    if self._cancel_refine:
                        break
                    chunk = pending_chunks.popleft()
                    batch_items = [
                        (_get_row_val(r, "lemma"), _get_row_val(r, "context"))
                        for r in chunk
                    ]
                    try:
                        res_dict = self._explainer.refine_words_batch(batch_items)
                    except ResponseTruncatedError as ex:
                        self._auto_refine_blocked_by_auth = False
                        if self._cancel_refine:
                            break
                        if len(chunk) > 1:
                            mid = len(chunk) // 2
                            left, right = chunk[:mid], chunk[mid:]
                            print(
                                f"AI 일괄 정제 응답 잘림({len(chunk)}개) "
                                f"→ {len(left)}개/{len(right)}개로 분할 재시도"
                            )
                            pending_chunks.appendleft(right)
                            pending_chunks.appendleft(left)
                            continue
                        reason = str(ex).strip() or "출력 토큰 상한에 도달해 응답이 잘렸습니다."
                        print(f"AI 일괄 정제 실패: {reason}")
                        self._last_refine_error = f"AI 정제 중단: {reason}"
                        self._failed_refine_rows.update(_refine_row_key(row) for row in chunk)
                        break
                    except Exception as ex:  # noqa: BLE001
                        reason = str(ex).strip() or type(ex).__name__
                        print(f"AI 일괄 정제 실패: {reason}")
                        self._last_refine_error = f"AI 정제 중단: {reason}"
                        if _is_auth_error(ex):
                            self._auto_refine_blocked_by_auth = True
                            break
                        self._failed_refine_rows.update(_refine_row_key(row) for row in chunk)
                        break

                    self._auto_refine_blocked_by_auth = False
                    if not isinstance(res_dict, dict):
                        res_dict = {}

                    for r in chunk:
                        if self._cancel_refine:
                            break
                        row_key = _refine_row_key(r)
                        row_id, lemma, _, _ = row_key
                        entry = res_dict.get(lemma)
                        exp = getattr(entry, "formatted_explanation", "")
                        if row_id and isinstance(exp, str) and exp.strip():
                            jlpt = getattr(entry, "jlpt", "").strip().upper() or "기타"
                            if self._vocab.update_refined_if_unchanged(r, jlpt, exp):
                                refined_count += 1
                                self._failed_refine_rows.discard(row_key)
                        elif row_id:
                            self._failed_refine_rows.add(row_key)
                        processed += 1
                        self._refine_signals.progress.emit(processed, tot)
            finally:
                self._refine_signals.finished.emit(refined_count)

        self._refine_thread = threading.Thread(target=_worker, daemon=True)
        self._refine_thread.start()

    def stop_refine(self) -> None:
        """정제 작업 취소 플래그 설정."""
        self._cancel_refine = True

    def _on_btn_refine_clicked(self) -> None:
        if self._is_refining:
            self.stop_refine()
            self._btn_refine.setText("중지 중…")
        else:
            if self._explainer is None:
                self._refine_status.setText("OPENAI_API_KEY가 설정되지 않았습니다.")
                self._refine_status.show()
                return
            self._failed_refine_rows.clear()
            if not self.has_unrefined_words(include_failed=True):
                self._refine_status.setText("모든 단어가 이미 정제되어 있습니다.")
                self._refine_status.show()
                return
            self.start_auto_refine(include_failed=True)

    def _on_refine_progress(self, current: int, total: int) -> None:
        self._refine_bar.setRange(0, total)
        self._refine_bar.setValue(current)
        self._refine_status.setText(f"{current}/{total} 정제 중…")

    def _on_refine_finished(self, _count: int) -> None:
        self._is_refining = False
        self._btn_refine.setText("AI 일괄 정제")
        self._refine_bar.hide()
        if self._last_refine_error:
            self._refine_status.setText(self._last_refine_error)
            self._refine_status.show()
        else:
            self._refine_status.hide()
        scroll_bar = (
            self._scroll_area.verticalScrollBar()
            if hasattr(self._scroll_area, "verticalScrollBar")
            else None
        )
        scroll_pos = (
            scroll_bar.value()
            if (scroll_bar and hasattr(scroll_bar, "value"))
            else 0
        )
        self.reload()
        if scroll_bar and hasattr(scroll_bar, "setValue"):
            activate = getattr(self._cards_layout, "activate", None)
            if callable(activate):
                activate()
            scroll_bar.setValue(scroll_pos)
            try:
                from PySide6.QtCore import QTimer

                if callable(QTimer):
                    QTimer.singleShot(0, scroll_bar, lambda: scroll_bar.setValue(scroll_pos))
            except Exception:  # noqa: BLE001, S110
                pass

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self._sync_manager is not None:
            self._sync_supabase()
        self.start_auto_refine(include_failed=False)

    def hideEvent(self, e) -> None:
        self._cancel_refine = True
        super().hideEvent(e)

    def closeEvent(self, e) -> None:
        self._cancel_refine = True
        super().closeEvent(e)
