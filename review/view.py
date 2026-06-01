"""단어장 리뷰 창 (PySide6).

저장한 단어 목록을 표로 보기 + 검색 + ★표시 + 삭제 + CSV 내보내기.
Ctrl+Shift+L 로 열림(main.py).
"""

from __future__ import annotations

from functools import partial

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

_COLS = ["단어", "읽기", "품사", "한국어 설명", "횟수", "최근", "★", "삭제"]


class ReviewWindow(QWidget):
    def __init__(self, vocab):
        super().__init__()
        self._vocab = vocab
        self.setWindowTitle("단어장")
        self.resize(960, 560)

        root = QVBoxLayout(self)

        # 상단 바: 검색 + 개수 + CSV
        top = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText("검색 (단어/뜻/설명)…")
        self._search.textChanged.connect(self._on_search)
        self._count = QLabel("")
        btn_csv = QPushButton("CSV 내보내기")
        btn_csv.clicked.connect(self._export_csv)
        btn_refresh = QPushButton("새로고침")
        btn_refresh.clicked.connect(self.reload)
        top.addWidget(self._search, 1)
        top.addWidget(self._count)
        top.addWidget(btn_refresh)
        top.addWidget(btn_csv)
        root.addLayout(top)

        # 표
        self._table = QTableWidget(0, len(_COLS))
        self._table.setHorizontalHeaderLabels(_COLS)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)      # 한국어 설명
        root.addWidget(self._table)

    # showEvent 에서 reload 하지 않음 — open_review() 가 항상 reload() 호출(이중 갱신 방지)

    # ---------- 데이터 ----------
    def reload(self):
        q = self._search.text().strip()
        rows = self._vocab.search(q) if q else self._vocab.all()
        self._table.setRowCount(0)
        for r in rows:
            self._add_row(r)
        # 검색 중엔 필터 결과 수 + 전체, 아니면 len(rows) 가 곧 전체 (별도 count 쿼리 불필요)
        if q:
            self._count.setText(f"{len(rows)}개 (검색) / 총 {self._vocab.count()}개")
        else:
            self._count.setText(f"총 {len(rows)}개")

    def _on_search(self, _text):
        self.reload()

    def _add_row(self, r):
        i = self._table.rowCount()
        self._table.insertRow(i)
        word = r["surface"] or r["lemma"]
        if r["lemma"] and r["lemma"] != word:
            word = f"{word} ({r['lemma']})"
        last = (r["last_seen"] or "")[:10]
        cells = [
            word, r["reading"] or "", r["pos"] or "",
            r["explanation"] or "",
            str(r["seen_count"]), last,
        ]
        for c, text in enumerate(cells):
            item = QTableWidgetItem(text)
            if c == 3:  # 한국어 설명은 툴팁으로 전체 보이게
                item.setToolTip(text)
            self._table.setItem(i, c, item)

        star = QPushButton("★" if r["starred"] else "☆")
        star.setFlat(True)
        star.clicked.connect(partial(self._toggle_star, r["id"], not r["starred"]))
        self._table.setCellWidget(i, 6, star)

        dele = QPushButton("✕")
        dele.setFlat(True)
        dele.clicked.connect(partial(self._delete, r["id"]))
        self._table.setCellWidget(i, 7, dele)

    # ---------- 동작 ----------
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
