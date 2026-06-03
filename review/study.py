"""단어장 SRS 복습 세션 (PySide6).

저장된 단어를 간격반복(SM-2)으로 복습.
- 앞면: 일본어 표면형(큰 글씨). 읽기·뜻은 가림.
- '정답 보기' → 뒷면: 읽기 + 한국어 설명(없으면 사전 뜻) + 예문. 빈 필드는 생략.
- 채점 3버튼(몰랐음/애매함/알았음) → srs.schedule → update_srs 영속화 → 다음 카드.
- 진행 표시(3/18), 끝에 요약. 빈 단어장·due 0이면 안내. Esc 닫기.
- 키보드: Space/Enter=정답, 1/2/3=채점.
"""

from __future__ import annotations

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

from review import srs

SESSION_CAP = 20  # 한 세션 최대 카드 수 (남으면 다음 세션)

_STYLE = """
#card { background:#1e2026; border:1px solid #3a3f4b; border-radius:14px; }
#progress { color:#9aa0ad; font-size:15px; }
#note { color:#c9a24a; font-size:14px; }
#surface { color:#ffffff; font-size:46px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#reading { color:#8fb6ff; font-size:24px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#meaning { color:#b7f5c8; font-size:22px; font-family:'Malgun Gothic','Yu Gothic UI',sans-serif; }
#context { color:#cfd6e4; font-size:19px; font-family:'Yu Gothic UI','Meiryo',sans-serif; }
#summary { color:#e8eaf0; font-size:22px; font-family:'Malgun Gothic',sans-serif; }
#revealBtn { background:#2e486e; color:#dbe9ff; border:1px solid #5a78c0; border-radius:9px; padding:11px 30px; font-size:18px; }
#revealBtn:hover { background:#3a5a8c; }
QPushButton#gForgot { background:#5a2e34; color:#ffd9de; border:1px solid #a05560; border-radius:9px; padding:11px 0; font-size:17px; }
QPushButton#gForgot:hover { background:#6e3a42; }
QPushButton#gVague { background:#5a4e2e; color:#fff0c9; border:1px solid #a08a55; border-radius:9px; padding:11px 0; font-size:17px; }
QPushButton#gVague:hover { background:#6e603a; }
QPushButton#gKnew { background:#2e5a3c; color:#d9ffe4; border:1px solid #55a070; border-radius:9px; padding:11px 0; font-size:17px; }
QPushButton#gKnew:hover { background:#3a6e4a; }
"""

# 채점 버튼 q → QSS objectName (색상 구분)
_GRADE_OBJ = {1: "gForgot", 3: "gVague", 5: "gKnew"}


class ReviewSession(QWidget):
    closed = Signal()  # 닫힐 때 → ReviewWindow.reload() 로 표 갱신

    def __init__(self, vocab):
        super().__init__()
        self._vocab = vocab
        self._today = date.today()
        self.setWindowTitle("복습")
        self.resize(640, 460)

        # 세션 큐: 오늘 due 중 상한까지. total_due 로 "남은 수" 표시.
        self._total_due = vocab.due_count()
        self._queue = vocab.due_cards(limit=SESSION_CAP)
        self._idx = 0
        self._reviewed = 0
        self._showing_back = False

        self._build()
        self._start()

    # ---------- UI 구성 ----------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        card = QFrame()
        card.setObjectName("card")
        root.addWidget(card)
        v = QVBoxLayout(card)
        v.setContentsMargins(28, 22, 28, 22)
        v.setSpacing(14)

        # 상단: 남은 수 note(좌) + 진행 progress(우)
        top = QHBoxLayout()
        self._note = QLabel("")
        self._note.setObjectName("note")
        self._progress = QLabel("")
        self._progress.setObjectName("progress")
        top.addWidget(self._note)
        top.addStretch()
        top.addWidget(self._progress)
        v.addLayout(top)

        v.addStretch()

        # 앞면 표면형 (가운데 큰 글씨)
        self._surface = QLabel("")
        self._surface.setObjectName("surface")
        self._surface.setWordWrap(True)
        self._surface.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(self._surface)

        # 뒷면 필드들 (정답 보기 전엔 숨김)
        self._reading = QLabel("")
        self._reading.setObjectName("reading")
        self._reading.setWordWrap(True)
        self._reading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._meaning = QLabel("")
        self._meaning.setObjectName("meaning")
        self._meaning.setWordWrap(True)
        self._meaning.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._context = QLabel("")
        self._context.setObjectName("context")
        self._context.setWordWrap(True)
        self._context.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for w in (self._reading, self._meaning, self._context):
            v.addWidget(w)

        # 빈 단어장/끝 요약
        self._summary = QLabel("")
        self._summary.setObjectName("summary")
        self._summary.setWordWrap(True)
        self._summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(self._summary)

        v.addStretch()

        # 정답 보기 버튼
        brow = QHBoxLayout()
        brow.addStretch()
        self._reveal_btn = QPushButton("정답 보기")
        self._reveal_btn.setObjectName("revealBtn")
        self._reveal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reveal_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # 키 포커스는 창이 보유
        self._reveal_btn.clicked.connect(self._reveal)
        brow.addWidget(self._reveal_btn)
        brow.addStretch()
        v.addLayout(brow)

        # 채점 버튼 3개 (뒷면에서만 보임)
        self._grade_host = QWidget()
        grow = QHBoxLayout(self._grade_host)
        grow.setContentsMargins(0, 0, 0, 0)
        grow.setSpacing(12)
        for label, q in srs.GRADES:
            b = QPushButton(label)
            b.setObjectName(_GRADE_OBJ[q])
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # 1/2/3 키가 버튼에 안 먹히고 창으로 가게
            b.clicked.connect(lambda _checked=False, qq=q: self._grade(qq))
            grow.addWidget(b, 1)
        v.addWidget(self._grade_host)

        self.setStyleSheet(_STYLE)
        # 모든 버튼 NoFocus + 창 StrongFocus → 키(Space/Enter/1/2/3/Esc)가 항상 keyPressEvent 로.
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # ---------- 흐름 ----------
    def _start(self) -> None:
        if not self._queue:
            self._show_empty()
        else:
            self._show_front()

    def _show_empty(self) -> None:
        for w in (self._surface, self._reading, self._meaning, self._context,
                  self._reveal_btn, self._grade_host):
            w.hide()
        self._note.setText("")
        self._progress.setText("")
        total = self._vocab.count()
        self._summary.setText(
            "단어장이 비었어요.\n캡처(Alt+C)로 모르는 단어를 먼저 모아보세요."
            if total == 0 else
            "오늘 복습할 카드가 없어요. 🎉\n내일 다시 오면 새 카드가 준비돼요."
        )
        self._summary.show()

    def _show_front(self) -> None:
        self._showing_back = False
        row = self._queue[self._idx]
        self._surface.setText(row["surface"] or row["lemma"] or "")
        self._surface.show()
        self._progress.setText(f"{self._idx + 1} / {len(self._queue)}")
        remaining = self._total_due - len(self._queue)
        self._note.setText(
            f"오늘 due {self._total_due}개 중 {len(self._queue)}개 (남은 {remaining}개는 다음에)"
            if remaining > 0 else ""
        )
        for w in (self._reading, self._meaning, self._context):
            w.hide()
        self._summary.hide()
        self._reveal_btn.show()
        self._grade_host.hide()
        self.setFocus()  # 키 포커스 창에 유지 (버튼 숨김/표시로 떠도는 것 방지)

    def _reveal(self) -> None:
        if self._showing_back or not self._queue:
            return
        self._showing_back = True
        row = self._queue[self._idx]
        # 한국어 설명 우선, 없으면 사전 뜻(gloss)
        self._set_field(self._reading, row["reading"] or "")
        self._set_field(self._meaning, row["explanation"] or row["gloss"] or "")
        self._set_field(self._context, row["context"] or "")
        self._reveal_btn.hide()
        self._grade_host.show()

    @staticmethod
    def _set_field(label: QLabel, text: str) -> None:
        """빈 필드는 숨김(생략)."""
        label.setText(text)
        label.setVisible(bool(text.strip()))

    def _grade(self, q: int) -> None:
        if not self._showing_back or self._idx >= len(self._queue):
            return  # 뒤집기 전 채점·중복 클릭 방지
        row = self._queue[self._idx]
        state = srs.CardState(
            interval=row["srs_interval"] or 0,
            ease=row["srs_ease"] if row["srs_ease"] is not None else srs.NEW_EASE,
            reps=row["srs_reps"] or 0,
            lapses=row["srs_lapses"] or 0,
        )
        ns = srs.schedule(state, q)
        due = srs.due_iso(self._today, ns.interval)
        self._vocab.update_srs(row["id"], due, ns.interval, ns.ease, ns.reps, ns.lapses)
        self._reviewed += 1
        self._idx += 1
        if self._idx < len(self._queue):
            self._show_front()
        else:
            self._show_summary()

    def _show_summary(self) -> None:
        for w in (self._surface, self._reading, self._meaning, self._context,
                  self._reveal_btn, self._grade_host):
            w.hide()
        self._note.setText("")
        self._progress.setText(f"{self._reviewed} / {len(self._queue)}")
        remaining = self._vocab.due_count()  # 방금 미룬 카드 빠진 오늘 남은 due
        tail = (f"\n오늘 더 복습할 카드: {remaining}개 (다시 시작하면 이어서)"
                if remaining > 0 else "\n오늘 복습 끝! 🎉")
        self._summary.setText(f"{self._reviewed}개 복습 완료." + tail)
        self._summary.show()

    # ---------- 키보드 ----------
    def keyPressEvent(self, e) -> None:
        k = e.key()
        if k == Qt.Key.Key_Escape:
            self.close()
            return
        if not self._queue or self._idx >= len(self._queue):
            return
        if not self._showing_back:
            if k in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._reveal()
        else:
            if k == Qt.Key.Key_1:
                self._grade(1)
            elif k == Qt.Key.Key_2:
                self._grade(3)
            elif k == Qt.Key.Key_3:
                self._grade(5)

    def closeEvent(self, e) -> None:
        self.closed.emit()
        super().closeEvent(e)
