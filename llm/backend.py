"""LLM 설명 백엔드 — 형태소/구절을 한국어로 짧게 설명.

기본 Gemini 3.1 Flash-Lite. 무료 키 소진(429 RESOURCE_EXHAUSTED) 시
유료키 → Claude 순으로 자동 폴백(ChainExplainer).

환경변수:
    GEMINI_API_KEY        무료 키
    GEMINI_API_KEY_PAID   유료 키 (과금 활성, 같은 SDK·다른 키) — 선택
    ANTHROPIC_API_KEY     Claude 백업 — 선택
    GEMINI_MODEL          기본 gemini-3.1-flash-lite (백업 gemini-3.5-flash)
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


class Explainer(ABC):
    @abstractmethod
    def explain(self, word: str, sentence: str) -> str: ...


class GeminiExplainer(Explainer):
    def __init__(self, api_key: str, model: str | None = None):
        from google import genai

        self._client = genai.Client(api_key=api_key)
        self._model = model or os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")

    def explain(self, word: str, sentence: str) -> str:
        r = self._client.models.generate_content(
            model=self._model, contents=PROMPT.format(word=word, sentence=sentence)
        )
        return (r.text or "").strip()


class ClaudeExplainer(Explainer):
    def __init__(self, api_key: str, model: str = "claude-haiku-4-5"):
        import anthropic

        self._client = anthropic.Anthropic(api_key=api_key)
        self._model = model

    def explain(self, word: str, sentence: str) -> str:
        r = self._client.messages.create(
            model=self._model,
            max_tokens=300,
            messages=[{"role": "user", "content": PROMPT.format(word=word, sentence=sentence)}],
        )
        return "".join(
            b.text for b in r.content if getattr(b, "type", None) == "text"
        ).strip()


class ChainExplainer(Explainer):
    """앞 백엔드부터 시도, 에러(429/quota 등)면 다음으로 폴백."""

    def __init__(self, backends: list[Explainer]):
        if not backends:
            raise ValueError("no LLM backend configured")
        self._backends = backends

    def explain(self, word: str, sentence: str) -> str:
        last_err: Exception | None = None
        for b in self._backends:
            try:
                txt = b.explain(word, sentence)
                if txt:
                    return txt
            except Exception as e:  # noqa: BLE001 — 폴백 위해 광범위 캐치
                last_err = e
        if last_err:
            raise last_err
        return ""


def build_explainer() -> Explainer | None:
    """환경변수의 키로 폴백 체인 구성. 키 하나도 없으면 None.

    각 백엔드 생성을 개별 try 로 감싼다 — 키는 있는데 SDK 미설치(예: anthropic)
    이거나 클라이언트 초기화 실패해도 startup 이 죽지 않고 그 백엔드만 건너뜀.
    """
    specs = [
        (os.environ.get("GEMINI_API_KEY"), GeminiExplainer),
        (os.environ.get("GEMINI_API_KEY_PAID"), GeminiExplainer),
        (os.environ.get("ANTHROPIC_API_KEY"), ClaudeExplainer),
    ]
    chain: list[Explainer] = []
    for key, cls in specs:
        if not key:
            continue
        try:
            chain.append(cls(key))
        except Exception as e:  # noqa: BLE001 — SDK 미설치/초기화 실패는 건너뜀
            print(f"LLM 백엔드 초기화 실패 ({cls.__name__}): {e}", file=sys.stderr)
    return ChainExplainer(chain) if chain else None
