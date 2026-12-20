"""단어장 SRS 복습 세션 (PySide6).

개선 사항:
1. 당일 오답 재학습 큐: '몰랐음(1)'을 누른 카드는 현재 세션 큐 끝에 다시 추가(최대 2회)하여
   당일 확실히 암기하고 넘어갈 수 있도록 지원.
2. 채점 버튼에 예상 복습 간격 동적 표시: 예) '1. 몰랐음 (다시)', '2. 애매함 (1일)', '3. 알았음 (6일)'.
3. 키보드 단축키: Space/Enter=정답 보기, 1/2/3=채점, Esc=닫기.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Callable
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

from config import SEMANTIC_BURY_ENABLED, SEMANTIC_BURY_THRESHOLD
from dictionary.wsd import RuriEmbeddingBackend, cosine_similarity
from review import srs
from review.card import expand_context_targets, get_jlpt_color, parse_card_explanation
from review.store import LEECH_LAPSE_THRESHOLD, compute_sibling_group_id


def format_review_meaning(raw_explanation: str | None, include_kanji: bool = True) -> str:
    """복습 화면용 뜻 포맷터: [문맥] 줄을 제외하고 핵심 뜻(및 선택적 한자 풀이)만 반환."""
    raw = (raw_explanation or "").strip()
    if not raw:
        return ""
    parsed = parse_card_explanation(raw)
    meaning = parsed.get("meaning", "").strip()
    kanji = parsed.get("kanji", "").strip() if include_kanji else ""
    parts = [p for p in (meaning, kanji) if p]
    if parts:
        return "\n".join(parts)
    if not include_kanji and parsed.get("kanji"):
        return ""
    return raw

SESSION_CAP = 20        # 한 세션 최대 신규/due 카드 수
MAX_REQUEUE_PER_CARD = 2  # 한 세션 내 오답 카드 최대 재출제 횟수

_DEFAULT_EMBEDDER_LOCK = threading.Lock()
_DEFAULT_EMBEDDER: RuriEmbeddingBackend | None = None


def _get_default_embedder() -> RuriEmbeddingBackend:
    global _DEFAULT_EMBEDDER
    if _DEFAULT_EMBEDDER is None:
        with _DEFAULT_EMBEDDER_LOCK:
            if _DEFAULT_EMBEDDER is None:
                _DEFAULT_EMBEDDER = RuriEmbeddingBackend()
    return _DEFAULT_EMBEDDER
STUDY_MODES = [
    ("standard", "일→한"),
    ("cloze", "빈칸 채우기"),
    ("reverse", "한→일"),
]


def _row_field(row, key: str, default=""):
    try:
        val = row[key]
        return default if val is None else val
    except (KeyError, IndexError, TypeError):
        return default


def apply_semantic_burying(
    cards: list,
    *,
    embedder=None,
    threshold: float = SEMANTIC_BURY_THRESHOLD,
    enabled: bool = SEMANTIC_BURY_ENABLED,
) -> tuple[list, list]:
    """유의어/동일 의미 군집 카드가 같은 세션에 몰리지 않도록 유사도 임계치 이상 카드를 다음 세션으로 분산.

    반환값: (kept_cards, buried_cards). 비활성화 또는 임베딩 미사용 시 (list(cards), []) 즉시 반환.
    """
    if not enabled or not cards or embedder is None:
        return list(cards), []
    avail_fn = getattr(embedder, "available", None)
    if callable(avail_fn) and not avail_fn():
        return list(cards), []
    encode_fn = getattr(embedder, "encode", None)
    if not callable(encode_fn):
        return list(cards), []

    kept: list = []
    kept_vecs: list[list[float]] = []
    buried: list = []

    for card in cards:
        lemma = str(_row_field(card, "lemma", "") or _row_field(card, "surface", "")).strip()
        meaning = str(_row_field(card, "explanation", "") or _row_field(card, "gloss", "")).strip()
        text = f"{lemma} {meaning}".strip() if meaning else lemma
        vec = encode_fn(text) if text else None
        if vec is None:
            kept.append(card)
            continue
        is_similar = any(cosine_similarity(vec, prev_vec) >= threshold for prev_vec in kept_vecs)
        if is_similar:
            buried.append(card)
        else:
            kept.append(card)
            kept_vecs.append(vec)
    return kept, buried


def mask_cloze_context(context: str, surface: str, lemma: str = "") -> str:
    """예문(context)에서 대상 단어(surface/lemma/어간)를 [ ___ ]로 마스킹."""
    ctx = (context or "").strip()
    if not ctx:
        return "[ ___ ]"
    first_line = ctx.splitlines()[0].strip()
    for target in expand_context_targets([surface, lemma]):
        if target in first_line:
            return first_line.replace(target, "[ ___ ]", 1)
    return f"{first_line}\n( [ ___ ] )"


def speak_japanese(text: str) -> bool:
    """OS 내장 음성 합성(Windows SAPI / macOS say / Linux espeak)으로 일본어 발음 비동기 재생."""
    clean = (text or "").strip()
    if not clean:
        return False

    def _run():
        try:
            if sys.platform == "win32":
                escaped = clean.replace("'", "''")
                ps_cmd = (
                    "Add-Type -AssemblyName System.Speech; "
                    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    "$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'ja*' } | Select-Object -First 1; "
                    "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
                    f"$s.Speak('{escaped}')"
                )
                subprocess.run(
                    ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
                    check=False,
                    timeout=10,
                )
            elif sys.platform == "darwin":
                subprocess.run(["say", "-v", "Kyoko", clean], check=False, timeout=10)
            else:
                subprocess.run(["espeak-ng", "-v", "ja", clean], check=False, timeout=10)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_run, daemon=True).start()
    return True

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
QPushButton#gForgot { background:#5a2e34; color:#ffd9de; border:1px solid #a05560; border-radius:9px; padding:11px 0; font-size:16px; }
QPushButton#gForgot:hover { background:#6e3a42; }
QPushButton#gVague { background:#5a4e2e; color:#fff0c9; border:1px solid #a08a55; border-radius:9px; padding:11px 0; font-size:16px; }
QPushButton#gVague:hover { background:#6e603a; }
QPushButton#gKnew { background:#2e5a3c; color:#d9ffe4; border:1px solid #55a070; border-radius:9px; padding:11px 0; font-size:16px; }
QPushButton#gKnew:hover { background:#3a6e4a; }
"""

_GRADE_OBJ = {1: "gForgot", 3: "gVague", 5: "gKnew"}


class ReviewSession(QWidget):
    closed = Signal()  # 닫힐 때 → ReviewWindow.reload() 로 표 갱신

    def __init__(
        self,
        vocab,
        *,
        scheduler: srs.BaseScheduler | None = None,
        clock_ms: Callable[[], int] | None = None,
        embedder=None,
        semantic_bury_enabled: bool = SEMANTIC_BURY_ENABLED,
        semantic_bury_threshold: float = SEMANTIC_BURY_THRESHOLD,
    ):
        super().__init__()
        self._vocab = vocab
        self._today = date.today()
        self._scheduler: srs.BaseScheduler = (
            scheduler if scheduler is not None else srs.DEFAULT_SCHEDULER
        )
        self._clock_ms: Callable[[], int] = (
            clock_ms if clock_ms is not None else (lambda: int(time.monotonic() * 1000))
        )
        self._embedder = embedder if embedder is not None else _get_default_embedder()
        self._semantic_bury_enabled = bool(semantic_bury_enabled)
        self._semantic_bury_threshold = float(semantic_bury_threshold)
        self._front_shown_ms: int | None = None
        self._revealed_ms: int | None = None
        self._last_answer_time_ms: int = 0

        self.setWindowTitle("단어 복습")
        self.resize(660, 480)

        self._total_due = vocab.due_count()
        raw_queue = list(vocab.due_cards(limit=SESSION_CAP * 3))
        ranked_queue = self._scheduler.rank_queue(raw_queue, self._today)
        kept_queue, self._buried_cards = apply_semantic_burying(
            ranked_queue,
            embedder=self._embedder,
            threshold=self._semantic_bury_threshold,
            enabled=self._semantic_bury_enabled,
        )
        self._queue = kept_queue[:SESSION_CAP]
        self._initial_count = len(self._queue)
        self._idx = 0
        self._reviewed = 0
        self._requeue_counts: dict[int, int] = {}  # row_id -> 당일 재출제 횟수
        self._db_updated_ids: set[int] = set()     # 첫 채점 시에만 DB SRS 업데이트
        self._scheduled_days_by_id: dict[int, int] = {}
        self._leech_ids: set[int] = set()          # 반복 오답(Leech) 감지 카드
        self._showing_back = False
        self._mode = "standard"
        self._mode_buttons: dict[str, QPushButton] = {}
        self._grade_buttons: dict[int, QPushButton] = {}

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

        top = QHBoxLayout()
        self._note = QLabel("")
        self._note.setObjectName("note")
        self._jlpt_badge = QLabel("")
        self._jlpt_badge.setObjectName("jlptBadge")
        self._progress = QLabel("")
        self._progress.setObjectName("progress")
        top.addWidget(self._note)
        for mode_id, mode_label in STUDY_MODES:
            mb = QPushButton(mode_label)
            mb.setCheckable(True)
            mb.setChecked(mode_id == self._mode)
            mb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            mb.setStyleSheet(
                "QPushButton { background:#252936; color:#9aa5ce; border:1px solid #3a3f4b; "
                "border-radius:6px; padding:3px 9px; font-size:12px; }"
                "QPushButton:checked { background:#3d59a1; color:#ffffff; border-color:#7aa2f7; font-weight:bold; }"
            )
            mb.clicked.connect(lambda _checked=False, m=mode_id: self.set_mode(m))
            self._mode_buttons[mode_id] = mb
            top.addWidget(mb)
        self._tts_btn = QPushButton("🔊 발음 (P)")
        self._tts_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._tts_btn.setStyleSheet(
            "QPushButton { background:#252936; color:#7dcfff; border:1px solid #3a3f4b; "
            "border-radius:6px; padding:3px 9px; font-size:12px; }"
        )
        self._tts_btn.clicked.connect(self._speak_current)
        top.addWidget(self._tts_btn)
        top.addStretch()
        top.addWidget(self._jlpt_badge)
        top.addWidget(self._progress)
        v.addLayout(top)

        v.addStretch()

        self._surface = QLabel("")
        self._surface.setObjectName("surface")
        self._surface.setWordWrap(True)
        self._surface.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(self._surface)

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

        self._summary = QLabel("")
        self._summary.setObjectName("summary")
        self._summary.setWordWrap(True)
        self._summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(self._summary)

        v.addStretch()

        brow = QHBoxLayout()
        brow.addStretch()
        self._reveal_btn = QPushButton("정답 보기 (Space)")
        self._reveal_btn.setObjectName("revealBtn")
        self._reveal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reveal_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._reveal_btn.clicked.connect(self._reveal)
        brow.addWidget(self._reveal_btn)
        brow.addStretch()
        v.addLayout(brow)

        self._grade_host = QWidget()
        grow = QHBoxLayout(self._grade_host)
        grow.setContentsMargins(0, 0, 0, 0)
        grow.setSpacing(12)
        for idx_btn, (label, q) in enumerate(srs.GRADES, start=1):
            b = QPushButton(f"{idx_btn}. {label}")
            b.setObjectName(_GRADE_OBJ[q])
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda _checked=False, qq=q: self._grade(qq))
            grow.addWidget(b, 1)
            self._grade_buttons[q] = b
        v.addWidget(self._grade_host)

        self.setStyleSheet(_STYLE)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # ---------- 흐름 ----------
    def _start(self) -> None:
        if not self._queue:
            self._show_empty()
        else:
            self._show_front()

    def _show_empty(self) -> None:
        for w in (self._surface, self._reading, self._meaning, self._context,
                  self._reveal_btn, self._grade_host, self._jlpt_badge):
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

    def _card_state(self, row) -> srs.CardState:
        return srs.CardState(
            interval=row["srs_interval"] or 0,
            ease=row["srs_ease"] if row["srs_ease"] is not None else srs.NEW_EASE,
            reps=row["srs_reps"] or 0,
            lapses=row["srs_lapses"] or 0,
        )

    def _update_grade_labels(self, row) -> None:
        """현재 카드의 상태에 따라 각 채점 버튼에 예상 복습 간격을 표시."""
        row_id = row["id"]
        is_requeued = row_id in self._db_updated_ids
        state = self._card_state(row)
        for idx_btn, (label, q) in enumerate(srs.GRADES, start=1):
            btn = self._grade_buttons.get(q)
            if btn is None:
                continue
            if q < 3:
                can_requeue = self._requeue_counts.get(row_id, 0) < MAX_REQUEUE_PER_CARD
                sub = "다시" if can_requeue else "1일"
            elif is_requeued:
                sub = "통과"
            else:
                ns = self._scheduler.schedule(state, q)
                sub = f"{ns.interval}일"
            btn.setText(f"{idx_btn}. {label} ({sub})")

    def set_mode(self, mode: str) -> None:
        """복습 모드 변경 (standard / cloze / reverse) 및 현재 카드 다시 표시."""
        if mode not in {m[0] for m in STUDY_MODES}:
            return
        self._mode = mode
        for m_id, btn in self._mode_buttons.items():
            btn.setChecked(m_id == mode)
        if self._queue and self._idx < len(self._queue):
            self._show_front()

    def _cycle_mode(self) -> None:
        order = [m[0] for m in STUDY_MODES]
        idx = order.index(self._mode) if self._mode in order else 0
        self.set_mode(order[(idx + 1) % len(order)])

    def _speak_current(self) -> bool:
        if not self._queue or self._idx >= len(self._queue):
            return False
        row = self._queue[self._idx]
        text = row["lemma"] or row["surface"] or row["reading"] or ""
        return speak_japanese(text)

    def _show_front(self) -> None:
        self._showing_back = False
        self._front_shown_ms = int(self._clock_ms())
        self._revealed_ms = None
        self._last_answer_time_ms = 0
        row = self._queue[self._idx]
        surf = row["lemma"] or row["surface"] or ""
        if self._mode == "cloze":
            ctx = row["context"] or ""
            front_txt = mask_cloze_context(ctx, row["surface"] or surf, surf) if ctx.strip() else surf
            self._surface.setStyleSheet("font-size:26px;" if ctx.strip() else "")
        elif self._mode == "reverse":
            meaning = format_review_meaning(
                row["explanation"] or row["gloss"] or "", include_kanji=False
            )
            front_txt = meaning if meaning else surf
            self._surface.setStyleSheet("font-size:24px; color:#b7f5c8;" if meaning else "")
        else:
            front_txt = surf
            self._surface.setStyleSheet("")
        self._surface.setText(front_txt)
        self._surface.show()
        self._progress.setText(f"{self._idx + 1} / {len(self._queue)}")

        is_retry = row["id"] in self._db_updated_ids
        lapses = row["srs_lapses"] or 0
        is_leech = row["id"] in self._leech_ids or lapses >= LEECH_LAPSE_THRESHOLD
        remaining = max(0, self._total_due - self._initial_count)
        if is_leech:
            self._note.setText("⚠ 자주 틀린 단어 · ★ 자동 중요 표시")
        elif is_retry:
            self._note.setText("오답 재확인 카드")
        elif remaining > 0:
            self._note.setText(
                f"오늘 복습 대상 {self._total_due}개 중 {self._initial_count}개 (남은 {remaining}개는 다음에)"
            )
        else:
            self._note.setText("")

        for w in (self._reading, self._meaning, self._context, self._jlpt_badge):
            w.hide()
        self._summary.hide()
        self._reveal_btn.show()
        self._grade_host.hide()
        self.setFocus()

    def _reveal(self) -> None:
        if self._showing_back or not self._queue:
            return
        self._showing_back = True
        now_ms = int(self._clock_ms())
        self._revealed_ms = now_ms
        if self._front_shown_ms is not None:
            self._last_answer_time_ms = max(0, now_ms - self._front_shown_ms)
        else:
            self._last_answer_time_ms = 0
        row = self._queue[self._idx]
        # Cloze / Reverse 모드에서도 뒷면엔 사전 기본형 일본어 단어를 명확히 복원하고 맥락/예문은 숨김
        self._surface.setStyleSheet("")
        self._surface.setText(row["lemma"] or row["surface"] or "")
        self._set_field(self._reading, row["reading"] or "")
        self._set_field(self._meaning, format_review_meaning(row["explanation"] or row["gloss"] or ""))
        self._context.clear()
        self._context.hide()

        jlpt_val = ""
        try:
            jlpt_val = str(row["jlpt"] or "").strip()
        except (KeyError, IndexError, TypeError):
            pass

        if jlpt_val:
            clean_jlpt = jlpt_val.upper()
            color = get_jlpt_color(clean_jlpt)
            text_color = (
                "#1a1b26" if clean_jlpt in ("N1", "N2", "N3", "N4", "N5") else "#ffffff"
            )
            self._jlpt_badge.setText(f"[JLPT {clean_jlpt}]")
            self._jlpt_badge.setStyleSheet(
                f"background-color: {color}; color: {text_color}; font-weight: bold; "
                "font-size: 13px; padding: 2px 8px; border-radius: 4px;"
            )
            self._jlpt_badge.show()
        else:
            self._jlpt_badge.setText("")
            self._jlpt_badge.hide()

        self._update_grade_labels(row)
        self._reveal_btn.hide()
        self._grade_host.show()

    @staticmethod
    def _set_field(label: QLabel, text: str) -> None:
        label.setText(text)
        label.setVisible(bool(text.strip()))

    def _grade(self, q: int) -> None:
        if not self._showing_back or self._idx >= len(self._queue):
            return
        row = self._queue[self._idx]
        row_id = row["id"]
        now_ms = int(self._clock_ms())
        answer_time_ms = max(0, int(self._last_answer_time_ms))
        grade_time_ms = (
            max(0, now_ms - self._revealed_ms) if self._revealed_ms is not None else 0
        )
        prev_interval = int(_row_field(row, "srs_interval", 0) or 0)
        prev_due = _row_field(row, "srs_due", None)
        is_requeued = row_id in self._db_updated_ids
        if is_requeued:
            is_new_card = False
            elapsed_days = 0.0
            scheduled_days = self._scheduled_days_by_id.get(row_id, 1)
        else:
            is_new_card = prev_due is None and int(_row_field(row, "srs_reps", 0) or 0) == 0
            elapsed_days = 0.0
            if prev_due:
                try:
                    due_d = srs.parse_date(str(prev_due))
                    elapsed_days = max(0.0, float((self._today - due_d).days + prev_interval))
                except Exception:
                    elapsed_days = float(prev_interval)
            # DB SRS 스케줄 갱신은 카드당 첫 채점 시에만 수행 (당일 재출제 통과로 간격이 부풀려지는 것 방지)
            state = self._card_state(row)
            ns, due = self._scheduler.next_due(state, q, self._today)
            scheduled_days = ns.interval
            self._scheduled_days_by_id[row_id] = scheduled_days
            self._vocab.update_srs(row_id, due, ns.interval, ns.ease, ns.reps, ns.lapses)
            self._db_updated_ids.add(row_id)
            self._reviewed += 1
            if q < 3 and ns.lapses >= LEECH_LAPSE_THRESHOLD:
                self._leech_ids.add(row_id)
                if hasattr(self._vocab, "set_star"):
                    self._vocab.set_star(row_id, True)

        if hasattr(self._vocab, "log_review"):
            try:
                sibling_id = compute_sibling_group_id(
                    str(_row_field(row, "context", "") or ""),
                    str(_row_field(row, "lemma", "") or _row_field(row, "surface", "") or ""),
                )
                self._vocab.log_review(
                    row_id,
                    q,
                    reviewed_at_ms=int(time.time() * 1000),
                    elapsed_days=elapsed_days,
                    scheduled_days=scheduled_days,
                    answer_time_ms=answer_time_ms,
                    grade_time_ms=grade_time_ms,
                    sibling_group_id=sibling_id,
                    is_new_card=is_new_card,
                )
            except Exception:  # noqa: BLE001
                pass

        # '몰랐음(q<3)' 선택 시 현재 세션 큐 끝에 재추가 (최대 MAX_REQUEUE_PER_CARD 회)
        if q < 3 and self._requeue_counts.get(row_id, 0) < MAX_REQUEUE_PER_CARD:
            self._requeue_counts[row_id] = self._requeue_counts.get(row_id, 0) + 1
            self._queue.append(row)

        self._idx += 1
        if self._idx < len(self._queue):
            self._show_front()
        else:
            self._show_summary()

    def _show_summary(self) -> None:
        for w in (self._surface, self._reading, self._meaning, self._context,
                  self._reveal_btn, self._grade_host, self._jlpt_badge):
            w.hide()
        self._note.setText("")
        self._progress.setText(f"{len(self._queue)} / {len(self._queue)}")
        remaining = self._vocab.due_count()
        requeued_total = sum(self._requeue_counts.values())
        requeue_info = f" (오답 재확인 {requeued_total}회 포함)" if requeued_total > 0 else ""
        tail = (
            f"\n오늘 더 복습할 카드: {remaining}개 (다시 시작하면 이어서)"
            if remaining > 0 else "\n오늘 복습 끝! 🎉"
        )
        self._summary.setText(f"{self._reviewed}개 카드 복습 완료{requeue_info}." + tail)
        self._summary.show()

    # ---------- 키보드 ----------
    def keyPressEvent(self, e) -> None:
        k = e.key()
        if k == Qt.Key.Key_Escape:
            self.close()
            return
        if not self._queue or self._idx >= len(self._queue):
            return
        if k == getattr(Qt.Key, "Key_M", 77):
            self._cycle_mode()
            return
        if k == getattr(Qt.Key, "Key_P", 80):
            self._speak_current()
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
