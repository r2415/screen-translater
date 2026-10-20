"""단어장 리뷰 및 관리 창 (PySide6).

개선 사항:
1. 인라인 편집 지원: 표의 '읽기', '한국어 설명', '예문' 셀을 더블클릭해 직접 수정하면 즉시 DB 저장.
2. ★ 중요 단어만 보기 토글 필터 추가.
3. 검색 대상 확장(단어·읽기·뜻·설명·예문) + CSV 내보내기.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from review.study import ReviewSession

_COLS = ["단어", "읽기 (편집)", "품사", "한국어 설명 (편집)", "예문 (편집)", "횟수", "최근", "다음 복습일", "★", "삭제"]
_EDITABLE_COLS = {1: "reading", 3: "explanation", 4: "context"}


class ReviewWindow(QWidget):
    def __init__(self, vocab):
        super().__init__()
        self._vocab = vocab
        self._session = None  # 복습 세션 창 참조 (GC 방지)
        self._loading = False
        self.setWindowTitle("단어장 (읽기·설명·예문 더블클릭 수정 가능)")
        self.resize(1160, 580)

        root = QVBoxLayout(self)

        # 상단 바: 복습 시작 + 검색 + ★필터 + 개수 + 새로고침 + CSV
        top = QHBoxLayout()
        self._btn_study = QPushButton("복습 시작")
        self._btn_study.clicked.connect(self._open_study)

        self._search = QLineEdit()
        self._search.setPlaceholderText("검색 (단어 / 읽기 / 한국어 설명 / 예문)…")
        self._search.textChanged.connect(self._on_search)

        self._btn_star_filter = QPushButton("★ 중요만")
        self._btn_star_filter.setCheckable(True)
        self._btn_star_filter.toggled.connect(lambda _checked: self.reload())

        self._count = QLabel("")
        btn_csv = QPushButton("CSV 내보내기")
        btn_csv.clicked.connect(self._export_csv)
        btn_refresh = QPushButton("새로고침")
        btn_refresh.clicked.connect(self.reload)

        top.addWidget(self._btn_study)
        top.addWidget(self._search, 1)
        top.addWidget(self._btn_star_filter)
        top.addWidget(self._count)
        top.addWidget(btn_refresh)
        top.addWidget(btn_csv)
        root.addLayout(top)

        # 표
        self._table = QTableWidget(0, len(_COLS))
        self._table.setHorizontalHeaderLabels(_COLS)
        self._table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)  # 한국어 설명
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)  # 예문
        self._table.itemChanged.connect(self._on_item_changed)
        root.addWidget(self._table)

    # ---------- 데이터 ----------
    def reload(self):
        self._loading = True
        try:
            q = self._search.text().strip()
            starred_only = self._btn_star_filter.isChecked()
            if q:
                rows = self._vocab.search(q, starred_only=starred_only)
            else:
                rows = self._vocab.all(starred_only=starred_only)

            self._table.setRowCount(0)
            for r in rows:
                self._add_row(r)

            total = self._vocab.count()
            if q or starred_only:
                self._count.setText(f"{len(rows)}개 (필터) / 총 {total}개")
            else:
                self._count.setText(f"총 {len(rows)}개")

            due = self._vocab.due_count()
            self._btn_study.setText(f"복습 시작 ({due})" if due else "복습 시작")
        finally:
            self._loading = False

    def _on_search(self, _text):
        self.reload()

    def _add_row(self, r):
        i = self._table.rowCount()
        self._table.insertRow(i)
        row_id = r["id"]
        word = r["surface"] or r["lemma"]
        if r["lemma"] and r["lemma"] != word:
            word = f"{word} ({r['lemma']})"
        last = (r["last_seen"] or "")[:10]
        due = (r["srs_due"] or "")[:10] or "신규"
        meaning_txt = r["explanation"] or r["gloss"] or ""
        context_txt = r["context"] or ""
        cells = [
            word,
            r["reading"] or "",
            r["pos"] or "",
            meaning_txt,
            context_txt,
            str(r["seen_count"]),
            last,
            due,
        ]
        for c, text in enumerate(cells):
            item = QTableWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, row_id)
            if c in (3, 4):
                item.setToolTip(text)
            if c not in _EDITABLE_COLS:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._table.setItem(i, c, item)

        star = QPushButton("★" if r["starred"] else "☆")
        star.setFlat(True)
        star.clicked.connect(
            lambda _checked=False, rid=row_id, val=not r["starred"]: self._toggle_star(rid, val)
        )
        self._table.setCellWidget(i, 8, star)

        dele = QPushButton("✕")
        dele.setFlat(True)
        dele.clicked.connect(lambda _checked=False, rid=row_id: self._delete(rid))
        self._table.setCellWidget(i, 9, dele)

    def _on_item_changed(self, item: QTableWidgetItem):
        if self._loading:
            return
        col = item.column()
        field_name = _EDITABLE_COLS.get(col)
        if not field_name:
            return
        row_id = item.data(Qt.ItemDataRole.UserRole)
        if row_id is None:
            return
        new_text = item.text().strip()
        item.setToolTip(new_text)
        if hasattr(self._vocab, "update_word"):
            self._vocab.update_word(int(row_id), **{field_name: new_text})

    # ---------- 동작 ----------
    def _open_study(self):
        self._session = ReviewSession(self._vocab)
        self._session.closed.connect(self.reload)
        self._session.show()
        self._session.raise_()
        self._session.activateWindow()

    def _toggle_star(self, row_id, value):
        self._vocab.set_star(row_id, value)
        self.reload()

    def _delete(self, row_id):
        self._vocab.delete(row_id)
        self.reload()

    def _export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "CSV로 내보내기", "vocab.csv", "CSV (*.csv)")
        if not path:
            return
        n = self._vocab.export_csv(path)
        self._count.setText(f"총 {self._vocab.count()}개 · {n}개 내보냄 → {path}")

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.hide()
