"""LLM 백엔드 — 단어/구절 한국어 설명 + 문장 한국어 번역.

기본 Gemini 3.1 Flash-Lite. 무료키 실패(429 할당량 소진 등) 시
유료키로 자동 전환.

환경변수:
    GEMINI_API_KEY        무료 키
    GEMINI_API_KEY_PAID   유료 키 (과금 활성, 같은 SDK·다른 키) — 선택
    GEMINI_MODEL          기본 gemini-3.1-flash-lite
"""

from __future__ import annotations

import os
import sys
from abc import ABC, abstractmethod

PROMPT = (
    "일본어 단어/구절 '{word}'가 다음 문장에서 어떤 의미인지 한국어로 1~2줄, 군더더기 없이 설명해줘.\n"
    "한자어면 각 한자의 음(한국 한자음)과 뜻도 간단히 덧붙여.\n"
    "**, * 같은 강조 표시는 쓰지 마(그대로 글자로 보임). 맥락을 모르겠으면 맥락 관련 내용은 아예 쓰지 마.\n"
    "문장: {sentence}"
)

TRANSLATE_PROMPT = (
    "다음 일본어 문장을 자연스러운 한국어로 번역해줘. 번역문만, 1~2줄로.\n"
    "**, * 같은 강조 표시나 부연 설명은 쓰지 마.\n"
    "문장: {sentence}"
)


class Explainer(ABC):
    @abstractmethod
    def explain(self, word: str, sentence: str) -> str: ...

    @abstractmethod
    def translate(self, sentence: str) -> str: ...


class GeminiExplainer(Explainer):
    def __init__(self, api_key: str, model: str | None = None):
        from google import genai

        self._client = genai.Client(api_key=api_key)
        self._model = model or os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")

    def _gen(self, contents: str) -> str:
        r = self._client.models.generate_content(model=self._model, contents=contents)
        return (r.text or "").strip()

    def explain(self, word: str, sentence: str) -> str:
        return self._gen(PROMPT.format(word=word, sentence=sentence))

    def translate(self, sentence: str) -> str:
        return self._gen(TRANSLATE_PROMPT.format(sentence=sentence))


class GeminiKeyFallback:
    """무료키 백엔드로 시도, 실패하면 유료키 백엔드로 영구 전환 후 재시도.

    무료키가 어떤 에러든(429 할당량 소진, 오타·권한 오류, 일시 장애) 유료키로
    넘어간다 — 유료키가 더 신뢰할 수 있는 키라서. 한 번 전환하면 그 세션 내내
    유료키만 쓴다(매 호출 무료키 먼저 때려 429 받는 낭비 방지).

    free/paid 는 같은 동작을 하는 두 백엔드(설명기든 OCR이든). run() 에
    '백엔드 하나를 받아 호출하는 람다'를 넘기면 적절한 키로 실행한다 —
    그래서 설명·번역·비전OCR 이 이 검증된 폴백 로직 하나를 공유한다.
    """

    def __init__(self, free, paid):
        self._free = free
        self._paid = paid
        self._active = free

    def run(self, fn):
        """active 백엔드로 fn 실행, 무료키면 실패 시 유료키로 전환 후 재시도."""
        # 시작 시점 백엔드를 스냅샷 — 동시 호출이 그새 _active 를 유료로 바꿔도
        # "내 호출은 무료로 시작했으니 유료 재시도해야 함" 판단이 흔들리지 않게.
        started = self._active
        try:
            return fn(started)
        except Exception as e:
            if started is self._paid:
                raise  # 이미 유료키로 시작했는데도 실패 → 더 넘어갈 곳 없음
            reason = "할당량 소진(429)" if _is_quota_error(e) else f"에러: {e}"
            print(f"무료키 실패({reason}) → 유료키로 전환", file=sys.stderr)
            self._active = self._paid
            return fn(self._paid)


class GeminiFallbackExplainer(Explainer):
    """무료→유료 키 폴백을 적용한 설명기. 폴백 로직은 GeminiKeyFallback 재사용."""

    def __init__(self, free: GeminiExplainer, paid: GeminiExplainer):
        self._fb = GeminiKeyFallback(free, paid)

    def explain(self, word: str, sentence: str) -> str:
        return self._fb.run(lambda b: b.explain(word, sentence))

    def translate(self, sentence: str) -> str:
        return self._fb.run(lambda b: b.translate(sentence))


def _is_quota_error(e: Exception) -> bool:
    return getattr(e, "code", None) == 429 or "RESOURCE_EXHAUSTED" in str(e)


def build_explainer() -> Explainer | None:
    """환경변수의 Gemini 키로 explainer 구성. 키 하나도 없으면 None.

    무료·유료 키 둘 다 있으면 무료키 실패 시 유료로 전환하는
    GeminiFallbackExplainer, 하나만 있으면 그 단독 explainer.
    각 키 초기화를 try 로 감싸 SDK 미설치/초기화 실패해도 startup 이 안 죽음.
    """
    def _make(key):
        if not key:
            return None
        try:
            return GeminiExplainer(key)
        except Exception as e:
            print(f"Gemini 초기화 실패: {e}", file=sys.stderr)
            return None
    free = _make(os.environ.get("GEMINI_API_KEY"))
    paid = _make(os.environ.get("GEMINI_API_KEY_PAID"))
    if free and paid:
        return GeminiFallbackExplainer(free, paid)
    return free or paid
