"""SRS(간격반복) 순수 로직 — SM-2. GUI·DB 무관, 단독 테스트 가능.

카드 상태(CardState) + 채점 품질 q(0~5) → 새 상태(schedule, 순수함수).
시간 의존(오늘 날짜)은 인자로 주입 → 테스트 가능. 날짜는 ISO 문자열 ↔ date 변환.

직접 검증:  python -m review.srs   (또는 .venv\\Scripts\\python.exe -m review.srs)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, timedelta

# 채점 버튼 → 품질 q 매핑. study UI 가 이 순서대로 버튼 3개 만든다.
GRADES = [("몰랐음", 1), ("애매함", 3), ("알았음", 5)]

NEW_EASE = 2.5   # 신규 카드 기본 용이도
MIN_EASE = 1.3   # 용이도 하한 (이보다 낮아지면 복습 간격이 안 늘어남)


@dataclass
class CardState:
    interval: int = 0        # 다음 복습까지 일수 (신규=0)
    ease: float = NEW_EASE   # 용이도 계수 (통과 시 간격 배수)
    reps: int = 0            # 연속 통과 횟수
    lapses: int = 0          # 실패 누적 횟수


class BaseScheduler(ABC):
    """차세대 신경망 SRS(RWKV-P / RWKV-Curve / FSRS-7) 대비 스케줄러 추상 인터페이스.

    예정일 기반(SM-2/FSRS) 및 동적 회상확률 큐 기반(RWKV-P/RWKV-Curve) 모두 수용.
    """

    @abstractmethod
    def schedule(self, state: CardState, q: int) -> CardState:
        """현재 카드 상태와 채점 품질 q(0~5)를 받아 새 CardState를 반환."""

    def next_due(self, state: CardState, q: int, today: date) -> tuple[CardState, str]:
        """채점 결과 새 상태와 다음 복습일 ISO 문자열(YYYY-MM-DD) 반환."""
        ns = self.schedule(state, q)
        return ns, due_iso(today, ns.interval)

    def predict_recall(self, state: CardState, elapsed_days: float) -> float:
        """경과일 기준 추정 회상 확률(0.0~1.0). 기본 지수 감쇠 근사."""
        if state.interval <= 0:
            return 0.0
        elapsed = max(0.0, float(elapsed_days))
        # interval 시점에 대략 0.9가 되도록 하는 단순 근사치
        import math

        rate = -math.log(0.9) / float(state.interval)
        return max(0.0, min(1.0, math.exp(-rate * elapsed)))

    def rank_queue(self, cards: list, today: date) -> list:
        """동적 회상확률/예정일 기반 복습 큐 정렬 훅 (기본은 입력 순서 유지)."""
        return list(cards)


class SM2Scheduler(BaseScheduler):
    """기본 SM-2 간격반복 스케줄러 구현체."""

    def schedule(self, state: CardState, q: int) -> CardState:
        """현재 상태 + 품질 q(0~5) → 새 상태 (SM-2). 순수함수, 날짜 무관."""
        if q < 3:  # 실패 — 처음부터 다시, interval 1일로 리셋
            reps = 0
            lapses = state.lapses + 1
            interval = 1
        else:      # 통과 — reps 단계별 간격
            if state.reps == 0:
                interval = 1
            elif state.reps == 1:
                interval = 6
            else:
                interval = round(state.interval * state.ease)  # 이전 간격 × 용이도
            reps = state.reps + 1
            lapses = state.lapses
        # 용이도 갱신 (통과·실패 공통). q 낮을수록 더 깎임. 하한 1.3.
        ease = state.ease + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
        ease = max(MIN_EASE, ease)
        return CardState(interval=interval, ease=ease, reps=reps, lapses=lapses)


DEFAULT_SCHEDULER: BaseScheduler = SM2Scheduler()


def schedule(state: CardState, q: int) -> CardState:
    """현재 상태 + 품질 q(0~5) → 새 상태 (SM-2). 순수함수, 날짜 무관."""
    return DEFAULT_SCHEDULER.schedule(state, q)


# ---------- 날짜 헬퍼 (ISO 문자열 ↔ date) ----------
def parse_date(s: str) -> date:
    """'YYYY-MM-DD'(또는 날짜시간) 문자열 → date. 앞 10자만 사용."""
    return date.fromisoformat(s[:10])


def format_date(d: date) -> str:
    return d.isoformat()  # 'YYYY-MM-DD'


def add_days(d: date, n: int) -> date:
    return d + timedelta(days=n)


def due_iso(today: date, interval: int) -> str:
    """오늘 + interval일 = 다음 복습일 ISO 문자열."""
    return format_date(add_days(today, interval))


def is_due(due: str | None, today: date) -> bool:
    """due 가 NULL(신규) 이거나 오늘 이하이면 복습 대상."""
    return due is None or parse_date(due) <= today


if __name__ == "__main__":
    import math

    # 스펙 예시: 신규+알았음→1, +알았음→6, +알았음→round(6*ease)
    s0 = CardState()                       # 신규: interval0 ease2.5 reps0
    s1 = schedule(s0, 5)
    assert s1.interval == 1 and s1.reps == 1, s1
    s2 = schedule(s1, 5)
    assert s2.interval == 6 and s2.reps == 2, s2
    s3 = schedule(s2, 5)
    assert s3.interval == round(6 * s2.ease) == 16, (s3.interval, s2.ease)

    # 실패(q=1): reps 리셋·lapses+1·interval1·용이도 0.54 하락
    sf = schedule(s2, 1)
    assert sf.reps == 0 and sf.lapses == 1 and sf.interval == 1, sf
    assert math.isclose(sf.ease, max(MIN_EASE, s2.ease - 0.54)), sf.ease

    # 애매함(q=3): 통과지만 용이도 0.14 하락
    sv = schedule(s1, 3)
    assert math.isclose(sv.ease, s1.ease - 0.14), sv.ease

    # 용이도 하한 1.3 (바닥에서 실패해도 안 내려감)
    assert schedule(CardState(ease=1.3), 1).ease == 1.3

    # 날짜 헬퍼
    assert due_iso(date(2026, 6, 3), 6) == "2026-06-09"
    assert is_due(None, date(2026, 6, 3))            # 신규 = 즉시 due
    assert is_due("2026-06-03", date(2026, 6, 3))    # 오늘 = due
    assert not is_due("2026-06-10", date(2026, 6, 3))  # 미래 = 아직

    print(f"SRS OK | s1={s1} | s2={s2} | s3={s3} | fail={sf}")
