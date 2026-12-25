"""LLM 백엔드 — 원샷(One-Shot) 비전/텍스트 분석 + 단어 설명 + 문장 번역.

특징:
1. 최신 기본 모델: Gemini 3.5 Flash-Lite (`gemini-3.5-flash-lite`),
   OpenAI 호환 기본 모델: `gpt-5.4-nano` (Groq `qwen/qwen3.8-27b`, DeepSeek, Ollama 지원).
2. 원샷(One-Shot) 분석 (`analyze_image` / `analyze_text`):
   단 1회 API 호출로 [일본어 원문 + 한국어 번역 + 문장 내 단어별 읽기·기본형·품사·한국어 뜻]을
   구조화된 JSON 으로 받아 API 호출 횟수·비용·대기 시간을 대폭 절감.
3. 이미지 경량화: WebP(Q85) + 최대 해상도 제한(1280px)으로 업로드 속도 향상 및 토큰 절약.
4. 스마트 키 폴백 (`GeminiKeyFallback`):
   무료키가 429(RPM 할당량 제한)나 일시 오류를 내면 쿨다운(기본 60초) 동안만 유료키를 쓰고,
   쿨다운 후 자동으로 무료키로 복귀하여 유료 과금을 최소화 (인증 오류 401/403 은 영구 전환).
"""

from __future__ import annotations

import base64
import hashlib
import inspect
import io
import ipaddress
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from config import (
    DEFAULT_GEMINI_MODEL,
    FREE_KEY_COOLDOWN_SEC,
    GEMINI_TIMEOUT_MS,
    LUNA_FALLBACK_MODEL,
    OPENAI_API_BASE_URL,
    VISION_MAX_DIM,
    VISION_WEBP_QUALITY,
    get_llm_backend,
    get_luna_fallback_key,
    get_openai_model,
    get_openai_timeout_ms,
)
from morph.tokenizer import (
    Morpheme,
    backfill_morph_readings,
    is_punct_token,
    to_hiragana,
)

SYSTEM_INSTRUCTION = (
    "너는 일본어-한국어 번역 및 학습 도우미다. "
    "모든 번역문, 단어 뜻, 문맥 설명, 한자 풀이는 반드시 일본어와 한국어만 사용해 작성하라. "
    "영어 단어, 영문 사전식 뜻, 괄호 안 영어 병기, 로마자(알파벳 발음 표기)는 절대 출력하지 마라. "
    "한자어는 한국어 훈음(예: 裏(속 리))으로만 설명하고, 일본어 외래어도 자연스러운 한국어 표기로 옮겨라. "
    "단, 일본어 원문 대사에 원래 영문 약어(HP, MP, OK 등)가 그대로 적혀 있는 경우만 예외로 유지하라."
)

PROMPT = (
    "일본어 단어/구절 '{word}'가 다음 문장에서 어떤 의미인지 한국어로 1~2줄, 군더더기 없이 설명해줘.\n"
    "규칙:\n"
    "- 반드시 일본어와 한국어만 사용해라. 영어 단어, 영문 사전 뜻, 괄호 영문 병기, 로마자는 절대 쓰지 마라.\n"
    "- 한자어면 각 한자의 한국어 훈음(예: 裏(속 리) · 切(끊을 절))만 간단히 덧붙여라.\n"
    "- **, * 같은 강조 표시는 쓰지 마(그대로 글자로 보임). 맥락을 모르겠으면 맥락 관련 내용은 아예 쓰지 마.\n"
    "문장: {sentence}"
)

DETAIL_EXPLAIN_PROMPT = (
    "일본어 단어/구절 '{word}'가 다음 문장에서 어떤 의미와 뉘앙스로 쓰였는지 한국어로 자세히 풀어줘.\n"
    "규칙:\n"
    "- 반드시 일본어와 한국어만 사용하라. 영어 단어·영문 사전 뜻·괄호 영문 병기·로마자·강조 기호(*, **)는 절대 쓰지 마라.\n"
    "- 반드시 아래 형식의 태그를 줄바꿈으로 구분해 출력하라:\n"
    "[핵심] 단어의 대표 한국어 뜻 1~3개 (사전식, 쉼표 구분)\n"
    "[문맥] 주어진 문장에서의 구체적인 의미, 뉘앙스, 활용/어감 설명 (1~2줄)\n"
    "[한자] 단어에 한자가 포함된 경우에만 각 한자를 '한자(한국어 훈음 · 音 음독 · 訓 훈독)' 형식으로 풀이 "
    "(표준 한국어 대표 훈음과 정확한 일본어 음독(가타카나)·훈독(히라가나)만 적고 임의로 음을 바꾸지 마라; "
    "예: 裏(속 리 · 音 リ · 訓 うら) · 切(끊을 절 · 音 セツ/サイ · 訓 きる)). 한자가 없으면 [한자] 줄은 생략하라.\n"
    "문장: {sentence}"
)

TRANSLATE_PROMPT = (
    "다음 일본어 문장을 자연스러운 한국어로 번역해줘. 번역문만, 1~2줄로.\n"
    "영어 단어·영문 병기·로마자·**, * 같은 강조 표시나 부연 설명은 절대 쓰지 마.\n"
    "문장: {sentence}"
)

BATCH_EXPLAIN_PROMPT = (
    "다음 일본어 문장에 등장하는 단어들의 문맥상 의미를 한국어로 간결하게 1줄씩 설명해줘.\n"
    "규칙:\n"
    "- 반드시 일본어와 한국어만 사용 (영어 단어, 영문 사전 뜻, 괄호 영문 병기, 로마자 절대 금지).\n"
    "- 한자어면 한국어 훈음(예: 裏(속 리))과 뜻 포함.\n"
    "- 강조 표시(*, **) 쓰지 말 것.\n"
    "- 각 단어(표제어)를 키로 하고 1줄 설명을 값으로 하는 JSON 객체로 반환해.\n"
    '출력 JSON 형식: {{"단어1": "설명1", "단어2": "설명2"}}\n'
    "문장: {sentence}\n"
    "단어 목록: {words}"
)

ONE_SHOT_VISION_PROMPT = (
    "이미지에 보이는 일본어 텍스트를 전사하고 한국어로 번역한 뒤, 핵심 단어를 추출해 JSON으로 답해줘.\n"
    "규칙:\n"
    "1. 언어 제한: 모든 번역과 단어 설명은 반드시 일본어·한국어만 사용하라. 영어 단어·영문 사전 뜻·괄호 영문 병기·로마자는 절대 출력하지 마라.\n"
    "2. sentence: 이미지의 일본어 원문 그대로 전사 (한 문장이 여러 줄로 접혀 있으면 한 줄로 잇고, 서로 다른 대사·말풍선만 \\n 구분. 후리가나는 제외).\n"
    "3. translation: 문맥에 맞는 자연스러운 한국어 번역 (영어 병기·강조 기호 없이).\n"
    "4. words: 학습 가치가 있는 주요 어절/단어 배열.\n"
    "   - 필수 제외: 1글자 단순 조사(の, が, は, を, に, で, と 등) 및 단순 구두점은 절대 포함하지 말 것.\n"
    "   - 동사·형용사 활용형은 어미까지 한 덩어리로 묶음 (예: 食べちゃった -> s:'食べちゃった', l:'食べる', r:'たべちゃった', p:'動詞').\n"
    "   - s: 문장 내 표면형, l: 사전 기본형, r: 한자를 반드시 모두 히라가나로 풀어쓴 읽기(한자·원문 그대로 금지, 예: 高台 -> たかだい), p: 품사, m: 문맥상 한국어 뜻(한자어면 한국어 훈음 예: 裏(속 리) 포함 1줄, 영어·강조 기호 금지), j: JLPT 등급(N1~N5 또는 기타)\n"
    "일본어 텍스트가 없으면 sentence, translation은 빈 문자열, words는 빈 배열로 반환.\n"
    '출력 JSON 형식: {"sentence":"...","translation":"...","words":[{"s":"...","l":"...","r":"...","p":"...","m":"...","j":"N3"}]}'
)

ONE_SHOT_TEXT_PROMPT = (
    "다음 일본어 문장을 자연스러운 한국어로 번역하고, 핵심 단어를 추출해 JSON으로 답해줘.\n"
    "규칙:\n"
    "1. 언어 제한: 번역과 단어 설명은 반드시 일본어·한국어만 사용하고, 영어 단어·영문 사전 뜻·괄호 영문 병기·로마자는 절대 쓰지 마라.\n"
    "2. translation: 문맥에 맞는 자연스러운 한국어 번역 (영어 병기·강조 기호 없이).\n"
    "3. words: 학습 가치가 있는 주요 어절/단어 배열 (1글자 단순 조사 및 구두점 제외, 동사·형용사 활용형은 한 덩어리).\n"
    "   - s: 표면형, l: 사전 기본형, r: 한자를 반드시 모두 히라가나로 풀어쓴 읽기(한자·원문 그대로 금지, 예: 高台 -> たかだい), p: 품사, m: 문맥상 한국어 뜻(한자어면 한국어 훈음 포함 1줄, 영어·강조 기호 금지), j: JLPT 등급(N1~N5 또는 기타)\n"
    '출력 JSON 형식: {{"sentence":"...","translation":"...","words":[{{"s":"...","l":"...","r":"...","p":"...","m":"...","j":"N3"}}]}}\n'
    "문장: {sentence}"
)

VOCAB_REFINE_PROMPT = (
    "다음 일본어 단어 목록에 대해 각 단어의 JLPT 등급(N1~N5 또는 기타)과 문맥을 반영한 정제된 사전식 의미를 JSON으로 답해줘.\n"
    "규칙:\n"
    "1. 언어 제한: 모든 뜻·뉘앙스·한자 풀이는 반드시 한국어와 일본어만 사용하라. 영어 단어·영문 사전 뜻·괄호 영문 병기·로마자 절대 금지.\n"
    "2. jlpt: N1, N2, N3, N4, N5 중 하나 (해당 없거나 불명확하면 기타).\n"
    "3. meaning: 단어의 핵심 의미/한국어 표제어 뜻 (간결하게 1~2개).\n"
    "4. nuance: 주어진 문맥에서의 뉘앙스나 용법 (1줄, 없으면 빈 문자열).\n"
    "5. kanji: 한자어인 경우 각 한자의 한국어 훈음 (예: 裏(속 리) · 切(끊을 절), 없으면 빈 문자열).\n"
    "6. 강조 표시(*, **) 쓰지 말 것.\n"
    '출력 JSON 형식: {{"단어": {{"jlpt": "N1", "meaning": "...", "nuance": "...", "kanji": "..."}}}}\n'
    "단어 및 문맥 목록:\n{items}"
)

_EN_PAREN_RE = re.compile(r"\s*[(\（]([A-Za-z0-9\s,;:/'\"~!?.\-+=&]+)[)\）]")


def strip_english_glosses(text: str) -> str:
    """한글·일본어 없이 영어만 들어 있는 괄호 주석((betrayal), （to eat） 등)을 제거한다.

    한국어 괄호, JLPT 등급(N1~N5), 원문 대문자 약어(HP, MP, OK 등)는 보존한다.
    """
    if not text:
        return ""

    def _repl(match: re.Match[str]) -> str:
        inner = match.group(1)
        has_lower = any("a" <= ch <= "z" for ch in inner)
        has_ascii_letter = any("A" <= ch <= "Z" or "a" <= ch <= "z" for ch in inner)
        has_sep = any(ch in inner for ch in (" ", "\t", ",", ";", "/"))
        if has_lower or (has_ascii_letter and has_sep):
            return ""
        return match.group(0)

    cleaned_lines: list[str] = []
    for line in str(text).splitlines():
        stripped = _EN_PAREN_RE.sub(_repl, line)
        stripped = re.sub(r"[ \t]{2,}", " ", stripped)
        stripped = re.sub(r"[ \t]+([.,!?。、])", r"\1", stripped)
        cleaned_lines.append(stripped.strip())
    return "\n".join(cleaned_lines).strip()


@dataclass
class RefinedEntry:
    """단어 정제 결과: JLPT 등급 + 사전식 의미 + 문맥 뉘앙스 + 한자 풀이 + 포맷된 설명."""

    jlpt: str
    meaning: str
    nuance: str = ""
    kanji: str = ""
    formatted_explanation: str = ""

    def __post_init__(self):
        if not self.formatted_explanation:
            parts = []
            if self.meaning:
                parts.append(f"[핵심] {self.meaning}")
            if self.nuance:
                parts.append(f"[문맥] {self.nuance}")
            if self.kanji:
                parts.append(f"[한자] {self.kanji}")
            self.formatted_explanation = "\n".join(parts)


@dataclass
class SceneAnalysis:
    """원샷 분석 결과: 원문 + 한국어 번역 + 형태소/단어 리스트."""

    sentence: str = ""
    translation: str = ""
    morphs: list[Morpheme] = field(default_factory=list)


class _LRUCache:
    """스레드 안전 경량 LRU 캐시."""

    def __init__(self, maxsize: int = 256):
        self._maxsize = maxsize
        self._lock = threading.Lock()
        self._data: OrderedDict[str, object] = OrderedDict()

    def get(self, key: str):
        with self._lock:
            if key not in self._data:
                return None
            self._data.move_to_end(key)
            return self._data[key]

    def put(self, key: str, value: object) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)


DHASH_MAX_DISTANCE = 4


def compute_dhash(image, hash_size: int = 8) -> int:
    """이미지의 64비트 지각 차이 해시(dHash) 계산. 미세 애니메이션/커서 무시 유사도 판별용."""
    try:
        from PIL import Image as PILImage

        if isinstance(image, str):
            image = PILImage.open(image)
        if not hasattr(image, "convert") or not hasattr(image, "size"):
            return 0
        w, h = image.size
        if w < 2 or h < 2:
            return 0
        resample = getattr(PILImage, "Resampling", PILImage).BILINEAR
        small = image.convert("L").resize((hash_size + 1, hash_size), resample)
        pixels = list(
            small.get_flattened_data()
            if hasattr(small, "get_flattened_data")
            else small.getdata()
        )
        bits = 0
        bit_idx = 0
        stride = hash_size + 1
        for y in range(hash_size):
            row_off = y * stride
            for x in range(hash_size):
                if pixels[row_off + x] > pixels[row_off + x + 1]:
                    bits |= 1 << bit_idx
                bit_idx += 1
        return bits
    except Exception:  # noqa: BLE001 — invalid images have no usable perceptual hash
        return 0


def hamming_distance(a: int, b: int) -> int:
    """두 정수 해시 간의 해밍 거리."""
    return (int(a) ^ int(b)).bit_count()


def encode_image_for_vision(
    image,
    max_dim: int = VISION_MAX_DIM,
    webp_quality: int = VISION_WEBP_QUALITY,
) -> tuple[bytes, str]:
    """이미지를 비전 API 전송용으로 최적화(작은 캡처 샤프닝 + 긴 변 제한 + WebP 인코딩, 실패 시 PNG)."""
    from PIL import Image as PILImage
    from PIL import ImageFilter

    if isinstance(image, str):
        image = PILImage.open(image)
    img = image.convert("RGB")
    w, h = img.size
    if w <= 0 or h <= 0:
        return b"", "image/png"
    # 작은 대사창/말풍선 캡처는 경미한 샤프닝과 고품질 WebP(Q92) 적용
    if max(w, h) < 400:
        img = img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=90, threshold=2))
        webp_quality = max(webp_quality, 92)
    if max_dim > 0 and max(w, h) > max_dim:
        scale = max_dim / float(max(w, h))
        new_w = max(1, round(w * scale))
        new_h = max(1, round(h * scale))
        resample = getattr(PILImage, "Resampling", PILImage).LANCZOS
        img = img.resize((new_w, new_h), resample)

    buf = io.BytesIO()
    try:
        img.save(buf, format="WEBP", quality=webp_quality)
        return buf.getvalue(), "image/webp"
    except (OSError, ValueError):
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue(), "image/png"


def _is_loopback_host(hostname: str) -> bool:
    """호스트명이 루프백 주소(localhost, 127.0.0.0/8, ::1 등)인지 판별."""
    host = hostname.strip().rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    ipv4_mapped = getattr(addr, "ipv4_mapped", None)
    return bool(ipv4_mapped is not None and ipv4_mapped.is_loopback)


def validate_openai_base_url(base_url: str) -> str:
    """OpenAI 호환 API base URL 검증 (원격은 https://만, http://는 루프백만 허용)."""
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("OPENAI_BASE_URL이 비어 있습니다.")

    parsed = urllib.parse.urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise ValueError(
            f"지원하지 않는 OPENAI_BASE_URL 스킴입니다: {parsed.scheme!r} (https:// 또는 루프백 http://만 허용)."
        )

    hostname = parsed.hostname
    if not hostname:
        raise ValueError(f"유효하지 않은 OPENAI_BASE_URL 호스트입니다: {cleaned!r}")

    # 잘못된 포트 형식/범위면 ValueError 발생
    _ = parsed.port

    if parsed.username is not None or parsed.password is not None:
        raise ValueError("OPENAI_BASE_URL에는 인증정보(user:pass@)를 포함할 수 없습니다.")

    if parsed.query or parsed.fragment:
        raise ValueError("OPENAI_BASE_URL에는 쿼리(?)나 프래그먼트(#)를 포함할 수 없습니다.")

    if scheme == "http" and not _is_loopback_host(hostname):
        raise ValueError(
            "원격 OPENAI_BASE_URL은 https://만 허용됩니다 "
            "(http://는 localhost, 127.0.0.1, ::1 등 루프백 주소만 허용)."
        )

    return cleaned


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """인증정보 및 캡처 데이터 유출 방지를 위해 HTTP 리다이렉트를 차단."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP redirect ({code}) is not allowed for OpenAI API requests",
            headers,
            fp,
        )


_OPENAI_URL_OPENER = urllib.request.build_opener(_NoRedirectHandler)


def _open_openai_request(
    base_url: str,
    api_key: str,
    payload: dict,
    timeout: float,
):
    """URL 검증 및 리다이렉트 차단을 적용한 OpenAI 호환 /chat/completions POST 요청."""
    validated_base = validate_openai_base_url(base_url)
    url = f"{validated_base}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "screen-translater/2.0",
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    return _OPENAI_URL_OPENER.open(req, timeout=timeout)


class ResponseTruncatedError(RuntimeError):
    """응답이 출력 토큰 상한에 도달해 잘렸을 때 발생하는 예외."""

    def __init__(self, message: str = "출력 토큰 상한에 도달해 응답이 잘렸습니다."):
        super().__init__(message)


def _is_gemini_truncated(resp) -> bool:
    candidates = getattr(resp, "candidates", None)
    if not isinstance(candidates, (list, tuple)) or not candidates:
        return False
    finish_reason = getattr(candidates[0], "finish_reason", None)
    name = getattr(finish_reason, "name", None)
    if isinstance(name, str) and name.upper() == "MAX_TOKENS":
        return True
    return isinstance(finish_reason, str) and finish_reason.strip().upper().endswith("MAX_TOKENS")


def post_openai_chat(
    base_url: str,
    api_key: str,
    payload: dict,
    timeout: float,
    *,
    require_complete: bool = False,
    raise_on_truncated: bool = False,
) -> str:
    """OpenAI 호환 /chat/completions HTTP POST 공통 헬퍼."""
    with _open_openai_request(base_url, api_key, payload, timeout) as resp:
        resp_obj = json.loads(resp.read().decode("utf-8"))
    choices = resp_obj.get("choices") or []
    if not choices:
        return ""
    choice = choices[0]
    msg = choice.get("message") or {}
    finish_reason = choice.get("finish_reason")
    if msg.get("refusal"):
        return "" if require_complete else (msg.get("content") or "").strip()
    if isinstance(finish_reason, str) and finish_reason.strip().lower() == "length":
        if raise_on_truncated:
            raise ResponseTruncatedError()
        if require_complete:
            return ""
    if require_complete and finish_reason != "stop":
        return ""
    return (msg.get("content") or "").strip()


OPENAI_SCENE_MAX_COMPLETION_TOKENS = 4096
OPENAI_TEXT_MAX_COMPLETION_TOKENS = 2048
OPENAI_REFINE_MAX_COMPLETION_TOKENS = 8192

SCENE_RESPONSE_FORMAT: dict[str, object] = {
    "type": "json_schema",
    "json_schema": {
        "name": "scene_analysis",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "sentence": {"type": "string"},
                "translation": {"type": "string"},
                "words": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "s": {"type": "string"},
                            "l": {"type": "string"},
                            "r": {"type": "string"},
                            "p": {"type": "string"},
                            "m": {"type": "string"},
                            "j": {
                                "type": "string",
                                "enum": ["N1", "N2", "N3", "N4", "N5", "기타"],
                            },
                        },
                        "required": ["s", "l", "r", "p", "m", "j"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["sentence", "translation", "words"],
            "additionalProperties": False,
        },
    },
}

# 세션 2에서 제거할 임시 호환 별칭
LUNA_SCENE_MAX_COMPLETION_TOKENS = OPENAI_SCENE_MAX_COMPLETION_TOKENS
LUNA_TEXT_MAX_COMPLETION_TOKENS = OPENAI_TEXT_MAX_COMPLETION_TOKENS
LUNA_REFINE_MAX_COMPLETION_TOKENS = OPENAI_REFINE_MAX_COMPLETION_TOKENS
LUNA_SCENE_RESPONSE_FORMAT = SCENE_RESPONSE_FORMAT


def openai_chat_payload(
    model: str,
    messages: list[dict],
    *,
    temperature: float,
    luna_fallback: bool = True,
    max_completion_tokens: int | None = None,
    response_format: dict | None = None,
) -> dict:
    payload: dict[str, object] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    if luna_fallback:
        payload["reasoning_effort"] = "none"
        if max_completion_tokens is not None:
            payload["max_completion_tokens"] = max_completion_tokens
        if response_format is not None:
            payload["response_format"] = response_format
    return payload


def _extract_json_string_field(raw: str, field: str, allow_partial: bool = False) -> str:
    pat = re.compile(rf'"{re.escape(field)}"\s*:\s*"((?:\\.|[^"\\])*)("?)', re.DOTALL)
    m = pat.search(raw)
    if not m:
        return ""
    val, closed = m.group(1), m.group(2)
    if not closed and not allow_partial:
        return ""
    val = val.removesuffix("\\")
    try:
        return json.loads(f'"{val}"').replace("\\n", "\n").strip()
    except (ValueError, RecursionError):
        return val.replace("\\n", "\n").strip()


def extract_partial_scene(raw: str) -> tuple[str, str]:
    """스트리밍 중인 미완성 JSON에서 원문(sentence)과 번역(translation)을 조기 추출."""
    if not raw:
        return "", ""
    sentence = _extract_json_string_field(raw, "sentence", allow_partial=False)
    translation = _extract_json_string_field(raw, "translation", allow_partial=True)
    return sentence, translation


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def _extract_json_dict(raw: str) -> dict | None:
    """LLM 응답 문자열에서 JSON 객체를 방어적으로 추출."""
    if not raw:
        return None
    text = raw.strip()
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()

    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except (ValueError, RecursionError):
        obj = None

    # 주석(//, /* */) 및 trailing comma 제거 방어 처리
    cleaned = re.sub(r"//.*$", "", text, flags=re.MULTILINE)
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except (ValueError, RecursionError):
        obj = None

    for candidate in (text, cleaned):
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(candidate[start : end + 1])
                if isinstance(obj, dict):
                    return obj
            except (ValueError, RecursionError):
                continue
    return None


_VALID_JLPT = {"N1", "N2", "N3", "N4", "N5", "기타"}
_JLPT_TOKEN_RE = re.compile(r"\b(N[1-5])\b")


def _normalize_jlpt(raw: str | None, *, default: str = "") -> str:
    """JLPT 등급 문자열을 N1~N5/기타 화이트리스트로 정규화."""
    cleaned = str(raw or "").strip().upper()
    if not cleaned:
        return default
    if cleaned in _VALID_JLPT:
        return cleaned
    m = _JLPT_TOKEN_RE.search(cleaned)
    if m:
        return m.group(1)
    return default


def parse_scene_json(raw: str, fallback_sentence: str = "", *, require_sentence: bool = False) -> SceneAnalysis:
    """원샷 JSON 문자열을 SceneAnalysis 로 파싱. 깨진 응답이어도 안전하게 복구."""
    data = _extract_json_dict(raw)
    if data is None:
        if require_sentence:
            return SceneAnalysis()
        cleaned = (raw or "").strip()
        if fallback_sentence:
            return SceneAnalysis(sentence=fallback_sentence, translation=cleaned, morphs=[])
        return SceneAnalysis(sentence=cleaned, translation="", morphs=[])

    sentence_value = data.get("sentence")
    if require_sentence and not isinstance(sentence_value, str):
        return SceneAnalysis()
    raw_sentence = str(sentence_value or fallback_sentence or "").replace("\\n", "\n").strip()
    lines = [ln.strip() for ln in raw_sentence.splitlines() if ln.strip()]
    sentence = "\n".join(lines)
    if require_sentence and not sentence:
        return SceneAnalysis()
    translation = strip_english_glosses(
        str(data.get("translation") or "").replace("\\n", "\n")
    ).strip()

    words_raw = data.get("words")
    morphs: list[Morpheme] = []
    _single_char_particles = {"の", "が", "は", "を", "に", "で", "と", "も", "へ", "か", "や"}
    if isinstance(words_raw, list):
        for item in words_raw:
            if not isinstance(item, dict):
                continue
            surface = str(item.get("s") or item.get("surface") or "").strip()
            if not surface:
                continue
            pos = str(item.get("p") or item.get("pos") or "").strip()
            if pos == "*":
                pos = ""
            # 1글자 단순 조사(の, が, は, を, に, で, と 등)는 칩 및 단어 목록에서 제외
            if len(surface) == 1 and (pos == "助詞" or pos.startswith("助詞") or surface in _single_char_particles):
                continue
            lemma = str(item.get("l") or item.get("lemma") or surface).strip()
            if not lemma or lemma == "*":
                lemma = surface
            reading_raw = str(item.get("r") or item.get("reading") or surface).strip()
            reading = to_hiragana(reading_raw) if reading_raw and reading_raw != "*" else surface
            meaning = strip_english_glosses(
                str(item.get("m") or item.get("meaning") or item.get("explanation") or "")
            ).strip()
            jlpt = _normalize_jlpt(item.get("j") or item.get("jlpt"), default="")
            punct = is_punct_token(surface, pos)
            morphs.append(
                Morpheme(
                    surface=surface,
                    lemma=lemma,
                    reading=reading,
                    pos=pos,
                    meaning=meaning,
                    jlpt=jlpt,
                    is_punct=punct,
                )
            )

    morphs = backfill_morph_readings(sentence, morphs)
    return SceneAnalysis(sentence=sentence, translation=translation, morphs=morphs)


def parse_refine_json(raw: str) -> dict[str, RefinedEntry]:
    """LLM 정제 JSON 응답을 파싱하여 {단어: RefinedEntry} 매핑 생성."""
    data = _extract_json_dict(raw)
    if not isinstance(data, dict):
        return {}
    result: dict[str, RefinedEntry] = {}
    for key, val in data.items():
        word = str(key).strip()
        if not word:
            continue
        if isinstance(val, dict):
            jlpt = _normalize_jlpt(val.get("jlpt"), default="기타")
            meaning = strip_english_glosses(str(val.get("meaning") or "")).strip()
            nuance = strip_english_glosses(str(val.get("nuance") or "")).strip()
            kanji = strip_english_glosses(str(val.get("kanji") or "")).strip()
            result[word] = RefinedEntry(
                jlpt=jlpt,
                meaning=meaning,
                nuance=nuance,
                kanji=kanji,
            )
        elif isinstance(val, str):
            meaning = strip_english_glosses(val).strip()
            result[word] = RefinedEntry(
                jlpt="기타",
                meaning=meaning,
            )
    return result


_SINGLE_CHAR_PARTICLES = {"の", "が", "は", "を", "に", "で", "と", "も", "へ", "か", "や"}


def _is_skip_prefetch_word(w: Morpheme) -> bool:
    if getattr(w, "is_punct", False):
        return True
    pos = getattr(w, "pos", "") or ""
    if pos in ("補助記号", "記号", "空白") or is_punct_token(getattr(w, "surface", ""), pos):
        return True
    surf = (getattr(w, "surface", "") or "").strip()
    if not surf:
        return True
    return bool(len(surf) == 1 and (pos == "助詞" or pos.startswith("助詞") or surf in _SINGLE_CHAR_PARTICLES))


def needs_prefetch(words: list[Morpheme]) -> bool:
    """원샷 결과에서 설명(meaning)이 누락된 학습 대상 단어가 하나라도 있으면 True."""
    if not words:
        return False
    for w in words:
        if _is_skip_prefetch_word(w):
            continue
        if not (getattr(w, "meaning", "") or "").strip():
            return True
    return False


def _accepts_is_cancelled(fn) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "is_cancelled" in params


class Explainer(ABC):
    @abstractmethod
    def explain(self, word: str, sentence: str) -> str: ...

    def explain_detail(self, word: str, sentence: str) -> str:
        """단어의 핵심 뜻 + 문맥 뉘앙스 + 한자 훈음/음독/훈독을 포함한 상세 설명 반환."""
        return self.explain(word, sentence)

    @abstractmethod
    def translate(self, sentence: str) -> str: ...

    def analyze_image(self, image, *, is_cancelled=None) -> SceneAnalysis:
        """캡처 이미지 → 원문 + 한국어 번역 + 단어 분석 (원샷). 미지원 백엔드는 NotImplementedError."""
        raise NotImplementedError

    def analyze_image_stream(self, image, on_partial=None, *, is_cancelled=None) -> SceneAnalysis:
        """스트리밍 원샷 분석: 원문/번역 조기 콜백 후 최종 SceneAnalysis 반환."""
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        return self.analyze_image(image)

    def analyze_text(self, sentence: str, *, is_cancelled=None) -> SceneAnalysis:
        """일본어 문장 텍스트 → 한국어 번역 + 단어 분석 (원샷)."""
        raise NotImplementedError

    def prefetch_explanations(
        self, sentence: str, words: list[Morpheme], *, is_cancelled=None
    ) -> dict[str, str]:
        """문장 내 핵심 단어들의 문맥 설명을 백그라운드 1회 배치 호출로 미리 캐시에 적재."""
        return {}

    def get_cached_explanation(self, word: str, sentence: str) -> str | None:
        """캐시에 이미 적재된 한국어 설명이 있으면 동기 반환, 없으면 None."""
        return None

    def get_cached_detail_explanation(self, word: str, sentence: str) -> str | None:
        """캐시에 이미 적재된 상세(핵심·문맥·한자) 설명이 있으면 동기 반환, 없으면 None."""
        return None

    def refine_words_batch(self, items: list[tuple[str, str]]) -> dict[str, RefinedEntry]:
        """단어 목록(단어, 문맥 문장)의 JLPT 등급 및 사전식 의미를 배치 정제."""
        return {}


def _scene_to_json(scene: SceneAnalysis) -> str:
    payload = {
        "sentence": scene.sentence,
        "translation": scene.translation,
        "words": [
            {
                "s": m.surface,
                "l": m.lemma,
                "r": m.reading,
                "p": m.pos,
                "m": getattr(m, "meaning", ""),
                "j": getattr(m, "jlpt", ""),
            }
            for m in (scene.morphs or [])
        ],
    }
    return json.dumps(payload, ensure_ascii=False)


class PersistentLLMCache:
    """SQLite 기반 영속 LLM 캐시 (앱 재시작 후에도 단어 설명·장면 분석 재사용)."""

    def __init__(self, db_path: Path | str):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS text_cache ("
                "  key TEXT PRIMARY KEY,"
                "  value TEXT,"
                "  updated_at REAL"
                ")"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS image_cache ("
                "  img_hash TEXT PRIMARY KEY,"
                "  dhash TEXT,"
                "  raw_json TEXT,"
                "  updated_at REAL"
                ")"
            )
            self._conn.commit()

    def get_text(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM text_cache WHERE key=?", (key,)
            ).fetchone()
            return str(row["value"]) if row and row["value"] else None

    def put_text(self, key: str, value: str) -> None:
        if not key or not value:
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO text_cache(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, time.time()),
            )
            self._conn.commit()

    def get_scene(
        self,
        img_hash: str,
        dhash: int | None = None,
        max_dist: int = DHASH_MAX_DISTANCE,
    ) -> SceneAnalysis | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT raw_json FROM image_cache WHERE img_hash=?", (img_hash,)
            ).fetchone()
            if row and row["raw_json"]:
                return parse_scene_json(str(row["raw_json"]))
            if dhash is not None and dhash != 0:
                rows = self._conn.execute(
                    "SELECT dhash, raw_json FROM image_cache WHERE dhash IS NOT NULL AND dhash != '0' "
                    "ORDER BY updated_at DESC LIMIT 200"
                ).fetchall()
                for r in rows:
                    try:
                        prev_dh = int(r["dhash"])
                    except (TypeError, ValueError):
                        continue
                    if prev_dh != 0 and hamming_distance(dhash, prev_dh) <= max_dist:
                        return parse_scene_json(str(r["raw_json"]))
        return None

    def put_scene(self, img_hash: str, dhash: int, scene: SceneAnalysis) -> None:
        if not img_hash or not (scene.sentence or scene.translation):
            return
        raw_json = _scene_to_json(scene)
        with self._lock:
            self._conn.execute(
                "INSERT INTO image_cache(img_hash, dhash, raw_json, updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(img_hash) DO UPDATE SET "
                "dhash=excluded.dhash, raw_json=excluded.raw_json, updated_at=excluded.updated_at",
                (img_hash, str(int(dhash)), raw_json, time.time()),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


# Legacy image entries may have serialized invalid API responses as valid scenes.
_VALIDATED_SCENE_PREFIX = "validated-scene:"


class _CachedTextExplainer(Explainer):
    """Gemini / OpenAI 호환 백엔드 공통 캐시·프롬프트·분석 로직."""

    def __init__(self):
        self._text_cache = _LRUCache(256)
        self._image_cache = _LRUCache(64)
        self._persistent_cache: PersistentLLMCache | None = None

    def enable_persistent_cache(self, db_path: Path | str) -> PersistentLLMCache:
        if self._persistent_cache is not None:
            try:
                self._persistent_cache.close()
            except Exception:  # noqa: BLE001, S110
                pass
        self._persistent_cache = PersistentLLMCache(db_path)
        return self._persistent_cache

    def _attach_persistent_cache(self, cache: PersistentLLMCache) -> None:
        self._persistent_cache = cache

    def close(self) -> None:
        cache = self._persistent_cache
        self._persistent_cache = None
        if cache is not None:
            try:
                cache.close()
            except Exception:  # noqa: BLE001, S110
                pass

    def _lookup_cached_scene(self, img_hash: str) -> SceneAnalysis | None:
        cached = self._image_cache.get(img_hash)
        if isinstance(cached, SceneAnalysis):
            return cached
        if self._persistent_cache is not None:
            try:
                persisted = self._persistent_cache.get_scene(_VALIDATED_SCENE_PREFIX + img_hash)
            except Exception as e:  # noqa: BLE001
                print(f"영속 이미지 캐시 조회 실패(무시): {e}", file=sys.stderr)
                persisted = None
            if persisted is not None and (persisted.sentence or persisted.translation):
                self._image_cache.put(img_hash, persisted)
                self._warm_cache(persisted)
                return persisted
        return None

    def _store_cached_scene(self, image, img_hash: str, scene: SceneAnalysis) -> None:
        if not (scene.sentence or scene.translation):
            return
        self._image_cache.put(img_hash, scene)
        if self._persistent_cache is not None:
            try:
                self._persistent_cache.put_scene(
                    _VALIDATED_SCENE_PREFIX + img_hash, compute_dhash(image), scene
                )
            except Exception as e:  # noqa: BLE001
                print(f"영속 이미지 캐시 저장 실패(무시): {e}", file=sys.stderr)

    @abstractmethod
    def _call_text_llm(
        self,
        prompt: str,
        json_mode: bool = False,
        *,
        is_cancelled=None,
        max_completion_tokens: int | None = None,
        response_format: dict | None = None,
        raise_on_truncated: bool = False,
    ) -> str: ...

    def _get_cached_text(self, key: str) -> str | None:
        cached = self._text_cache.get(key)
        if isinstance(cached, str) and cached:
            return cached
        if self._persistent_cache is not None:
            try:
                persisted = self._persistent_cache.get_text(key)
            except Exception as e:  # noqa: BLE001
                print(f"영속 텍스트 캐시 조회 실패(무시): {e}", file=sys.stderr)
                persisted = None
            if persisted:
                self._text_cache.put(key, persisted)
                return persisted
        return None

    def _put_cached_text(self, key: str, value: str) -> None:
        if not value:
            return
        self._text_cache.put(key, value)
        if self._persistent_cache is not None:
            try:
                self._persistent_cache.put_text(key, value)
            except Exception as e:  # noqa: BLE001
                print(f"영속 텍스트 캐시 저장 실패(무시): {e}", file=sys.stderr)

    def explain(self, word: str, sentence: str) -> str:
        cache_key = f"exp:{word}|{sentence}"
        cached = self._get_cached_text(cache_key)
        if cached:
            return cached
        res = strip_english_glosses(
            self._call_text_llm(PROMPT.format(word=word, sentence=sentence), json_mode=False)
        )
        self._put_cached_text(cache_key, res)
        return res

    def explain_detail(self, word: str, sentence: str) -> str:
        cache_key = f"detail:{word}|{sentence}"
        cached = self._get_cached_text(cache_key)
        if cached:
            return cached
        res = strip_english_glosses(
            self._call_text_llm(
                DETAIL_EXPLAIN_PROMPT.format(word=word, sentence=sentence), json_mode=False
            )
        )
        self._put_cached_text(cache_key, res)
        return res

    def translate(self, sentence: str) -> str:
        cache_key = f"tr:{sentence}"
        cached = self._get_cached_text(cache_key)
        if cached:
            return cached
        res = strip_english_glosses(
            self._call_text_llm(TRANSLATE_PROMPT.format(sentence=sentence), json_mode=False)
        )
        self._put_cached_text(cache_key, res)
        return res

    def get_cached_explanation(self, word: str, sentence: str) -> str | None:
        return self._get_cached_text(f"exp:{word}|{sentence}")

    def get_cached_detail_explanation(self, word: str, sentence: str) -> str | None:
        return self._get_cached_text(f"detail:{word}|{sentence}")

    def prefetch_explanations(
        self, sentence: str, words: list[Morpheme], *, is_cancelled=None
    ) -> dict[str, str]:
        if is_cancelled is not None and is_cancelled():
            return {}
        sentence = (sentence or "").strip()
        if not sentence or not words:
            return {}
        targets = []
        for w in words:
            if _is_skip_prefetch_word(w):
                continue
            lemma = getattr(w, "lemma", "") or getattr(w, "surface", "")
            pre_m = (getattr(w, "meaning", "") or "").strip()
            if pre_m:
                if lemma:
                    self._text_cache.put(f"exp:{lemma}|{sentence}", pre_m)
                if getattr(w, "surface", ""):
                    self._text_cache.put(f"exp:{w.surface}|{sentence}", pre_m)
                continue
            if lemma and not self._text_cache.get(f"exp:{lemma}|{sentence}"):
                targets.append(lemma)
        if not targets:
            return {}
        unique_targets = list(dict.fromkeys(targets))
        prompt = BATCH_EXPLAIN_PROMPT.format(
            sentence=sentence, words=", ".join(unique_targets)
        )
        try:
            if is_cancelled is None or "_call_text_llm" in self.__dict__:
                raw = self._call_text_llm(prompt, json_mode=True)
            else:
                raw = self._call_text_llm(prompt, json_mode=True, is_cancelled=is_cancelled)
            if is_cancelled is not None and is_cancelled():
                return {}
            data = _extract_json_dict(raw) or {}
        except Exception:  # noqa: BLE001 — prefetch failures do not interrupt the active result
            return {}
        result = {}
        for w in words:
            if _is_skip_prefetch_word(w):
                continue
            val = data.get(w.lemma) or data.get(w.surface)
            if val and isinstance(val, str):
                cleaned = strip_english_glosses(val).strip()
                result[w.lemma] = cleaned
                if w.lemma:
                    self._text_cache.put(f"exp:{w.lemma}|{sentence}", cleaned)
                if w.surface:
                    self._text_cache.put(f"exp:{w.surface}|{sentence}", cleaned)
        return result

    def refine_words_batch(self, items: list[tuple[str, str]]) -> dict[str, RefinedEntry]:
        if not items:
            return {}
        lines = [f"- {w} (문맥: {s})" if s else f"- {w}" for w, s in items if w]
        if not lines:
            return {}
        prompt = VOCAB_REFINE_PROMPT.format(items="\n".join(lines))
        try:
            if "_call_text_llm" in self.__dict__:
                raw = self._call_text_llm(prompt, json_mode=True)
            else:
                raw = self._call_text_llm(
                    prompt,
                    json_mode=True,
                    max_completion_tokens=OPENAI_REFINE_MAX_COMPLETION_TOKENS,
                    raise_on_truncated=True,
                )
            return parse_refine_json(raw)
        except Exception as e:
            if (
                isinstance(e, ResponseTruncatedError)
                or _is_quota_error(e)
                or _is_auth_error(e)
                or _is_timeout_or_network_error(e)
            ):
                raise
            return {}

    def analyze_text(self, sentence: str, *, is_cancelled=None) -> SceneAnalysis:
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        sentence = (sentence or "").strip()
        if not sentence:
            return SceneAnalysis()
        cache_key = f"scene:{sentence}"
        cached = self._text_cache.get(cache_key)
        if isinstance(cached, SceneAnalysis):
            return cached
        prompt = ONE_SHOT_TEXT_PROMPT.format(sentence=sentence)
        if "_call_text_llm" in self.__dict__:
            raw = self._call_text_llm(prompt, json_mode=True)
        else:
            raw = self._call_text_llm(
                prompt,
                json_mode=True,
                is_cancelled=is_cancelled,
                response_format=SCENE_RESPONSE_FORMAT,
            )
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        scene = parse_scene_json(raw, fallback_sentence=sentence)
        if scene.translation or scene.morphs:
            self._text_cache.put(cache_key, scene)
            self._warm_cache(scene)
        return scene

    def _warm_cache(self, scene: SceneAnalysis) -> None:
        if not scene.sentence:
            return
        if scene.translation:
            self._put_cached_text(f"tr:{scene.sentence}", scene.translation)
        for m in scene.morphs:
            if m.meaning:
                self._put_cached_text(f"exp:{m.lemma}|{scene.sentence}", m.meaning)
                self._put_cached_text(f"exp:{m.surface}|{scene.sentence}", m.meaning)


class GeminiExplainer(_CachedTextExplainer):
    def __init__(
        self,
        api_key: str,
        model: str | None = None,
        vision_model: str | None = None,
        timeout_ms: int = GEMINI_TIMEOUT_MS,
    ):
        super().__init__()
        from google import genai
        from google.genai import types

        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=timeout_ms),
        )
        self._model = (
            model
            or os.environ.get("GEMINI_MODEL", "").strip()
            or DEFAULT_GEMINI_MODEL
        )
        self._vision_model = (
            vision_model
            or os.environ.get("GEMINI_VISION_MODEL", "").strip()
            or self._model
        )

    def _call_text_llm(
        self,
        prompt: str,
        json_mode: bool = False,
        *,
        is_cancelled=None,
        max_completion_tokens: int | None = None,
        response_format: dict | None = None,
        raise_on_truncated: bool = False,
    ) -> str:
        if "_gen" in self.__dict__:
            return self._gen(prompt, json_mode=json_mode)
        return self._gen(
            prompt,
            json_mode=json_mode,
            is_cancelled=is_cancelled,
            raise_on_truncated=raise_on_truncated,
        )

    def _gen(
        self,
        contents,
        model: str | None = None,
        json_mode: bool = False,
        *,
        is_cancelled=None,
        raise_on_truncated: bool = False,
    ) -> str:
        from google.genai import types

        if is_cancelled is not None and is_cancelled():
            return ""
        target_model = model or self._model
        if json_mode:
            try:
                cfg = types.GenerateContentConfig(
                    response_mime_type="application/json",
                    system_instruction=SYSTEM_INSTRUCTION,
                    temperature=0.2,
                )
                r = self._client.models.generate_content(
                    model=target_model, contents=contents, config=cfg
                )
                if raise_on_truncated and _is_gemini_truncated(r):
                    raise ResponseTruncatedError()
                return (r.text or "").strip()
            except Exception as e:
                if (
                    isinstance(e, ResponseTruncatedError)
                    or _is_quota_error(e)
                    or _is_auth_error(e)
                    or _is_timeout_or_network_error(e)
                    or (is_cancelled is not None and is_cancelled())
                ):
                    raise
        if is_cancelled is not None and is_cancelled():
            return ""
        cfg = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.2,
        )
        r = self._client.models.generate_content(
            model=target_model, contents=contents, config=cfg
        )
        if raise_on_truncated and _is_gemini_truncated(r):
            raise ResponseTruncatedError()
        return (r.text or "").strip()

    def analyze_image(self, image, *, is_cancelled=None) -> SceneAnalysis:
        from google.genai import types

        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        img_bytes, mime_type = encode_image_for_vision(image)
        if not img_bytes:
            return SceneAnalysis()
        img_hash = hashlib.md5(img_bytes).hexdigest()
        cached = self._lookup_cached_scene(img_hash)
        if cached is not None:
            return cached

        part = types.Part.from_bytes(data=img_bytes, mime_type=mime_type)
        if "_gen" in self.__dict__:
            raw = self._gen([part, ONE_SHOT_VISION_PROMPT], model=self._vision_model, json_mode=True)
        else:
            raw = self._gen(
                [part, ONE_SHOT_VISION_PROMPT],
                model=self._vision_model,
                json_mode=True,
                is_cancelled=is_cancelled,
            )
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        scene = parse_scene_json(raw, require_sentence=True)
        self._store_cached_scene(image, img_hash, scene)
        self._warm_cache(scene)
        return scene

    def analyze_image_stream(self, image, on_partial=None, *, is_cancelled=None) -> SceneAnalysis:
        from google.genai import types

        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        img_bytes, mime_type = encode_image_for_vision(image)
        if not img_bytes:
            return SceneAnalysis()
        img_hash = hashlib.md5(img_bytes).hexdigest()
        cached = self._lookup_cached_scene(img_hash)
        if cached is not None:
            return cached

        # 테스트 등에서 _gen을 직접 목킹했거나 스트림 API가 없으면 기존 analyze_image 사용
        stream_fn = getattr(self._client.models, "generate_content_stream", None)
        if "_gen" in self.__dict__ or not callable(stream_fn):
            return self.analyze_image(image, is_cancelled=is_cancelled)

        part = types.Part.from_bytes(data=img_bytes, mime_type=mime_type)
        cfg = types.GenerateContentConfig(
            response_mime_type="application/json",
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.2,
        )
        chunks: list[str] = []
        last_sent, last_trans = "", ""
        stream_iter = None
        try:
            stream_iter = stream_fn(
                model=self._vision_model,
                contents=[part, ONE_SHOT_VISION_PROMPT],
                config=cfg,
            )
            for chunk in stream_iter:
                if is_cancelled is not None and is_cancelled():
                    return SceneAnalysis()
                txt = getattr(chunk, "text", None) or ""
                if not txt:
                    continue
                chunks.append(txt)
                if on_partial is not None:
                    sent, trans = extract_partial_scene("".join(chunks))
                    trans = strip_english_glosses(trans) if trans else ""
                    if (sent or trans) and (sent != last_sent or trans != last_trans):
                        last_sent, last_trans = sent, trans
                        on_partial(sent, trans)
        except Exception as e:
            if is_cancelled is not None and is_cancelled():
                return SceneAnalysis()
            if (
                _is_quota_error(e)
                or _is_auth_error(e)
                or _is_timeout_or_network_error(e)
            ):
                raise
            return self.analyze_image(image, is_cancelled=is_cancelled)
        finally:
            if stream_iter is not None and hasattr(stream_iter, "close"):
                try:
                    stream_iter.close()
                except Exception:  # noqa: BLE001, S110
                    pass

        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        raw = "".join(chunks).strip()
        if not raw:
            return self.analyze_image(image, is_cancelled=is_cancelled)
        scene = parse_scene_json(raw, require_sentence=True)
        self._store_cached_scene(image, img_hash, scene)
        self._warm_cache(scene)
        return scene


class OpenAIExplainer(_CachedTextExplainer):
    """공식 OpenAI API 1급 백엔드 (기본 모델: gpt-6-luna)."""

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        timeout_sec: float | None = None,
    ):
        super().__init__()
        self._api_key = api_key.strip()
        self._base_url = validate_openai_base_url(
            OPENAI_API_BASE_URL if base_url is None else base_url
        )
        self._model = (model or "").strip() or get_openai_model()
        self._timeout = (
            float(timeout_sec)
            if (timeout_sec is not None and timeout_sec > 0)
            else (get_openai_timeout_ms() / 1000.0)
        )

    def _call_text_llm(
        self,
        prompt: str,
        json_mode: bool = False,
        *,
        is_cancelled=None,
        max_completion_tokens: int | None = None,
        response_format: dict | None = None,
        raise_on_truncated: bool = False,
    ) -> str:
        messages = [
            {"role": "system", "content": SYSTEM_INSTRUCTION},
            {"role": "user", "content": prompt},
        ]
        if "_chat" in self.__dict__:
            return self._chat(messages, json_mode=json_mode)
        return self._chat(
            messages,
            json_mode=json_mode,
            is_cancelled=is_cancelled,
            max_completion_tokens=max_completion_tokens,
            response_format=response_format,
            raise_on_truncated=raise_on_truncated,
        )

    def _chat(
        self,
        messages: list[dict],
        json_mode: bool = False,
        *,
        is_cancelled=None,
        max_completion_tokens: int | None = None,
        response_format: dict | None = None,
        raise_on_truncated: bool = False,
    ) -> str:
        if is_cancelled is not None and is_cancelled():
            return ""
        limit = (
            max_completion_tokens
            if max_completion_tokens is not None
            else (
                OPENAI_SCENE_MAX_COMPLETION_TOKENS
                if json_mode
                else OPENAI_TEXT_MAX_COMPLETION_TOKENS
            )
        )
        effective_response_format = (
            response_format
            if response_format is not None
            else ({"type": "json_object"} if json_mode else None)
        )
        payload = openai_chat_payload(
            self._model,
            messages,
            temperature=0.2,
            max_completion_tokens=limit,
            response_format=effective_response_format,
        )
        post_kwargs = {"raise_on_truncated": True} if raise_on_truncated else {}
        if is_cancelled is not None and is_cancelled():
            return ""
        return post_openai_chat(
            self._base_url,
            self._api_key,
            payload,
            self._timeout,
            require_complete=True,
            **post_kwargs,
        )

    def analyze_image(self, image, *, is_cancelled=None) -> SceneAnalysis:
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        img_bytes, mime_type = encode_image_for_vision(image)
        if not img_bytes:
            return SceneAnalysis()
        img_hash = hashlib.md5(img_bytes).hexdigest()
        cached = self._lookup_cached_scene(img_hash)
        if cached is not None:
            return cached

        b64 = base64.b64encode(img_bytes).decode("ascii")
        messages = [
            {"role": "system", "content": SYSTEM_INSTRUCTION},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": ONE_SHOT_VISION_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime_type};base64,{b64}"},
                    },
                ],
            },
        ]
        if "_chat" in self.__dict__:
            raw = self._chat(messages, json_mode=True)
        else:
            raw = self._chat(
                messages,
                json_mode=True,
                is_cancelled=is_cancelled,
                response_format=SCENE_RESPONSE_FORMAT,
            )
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        scene = parse_scene_json(raw, require_sentence=True)
        self._store_cached_scene(image, img_hash, scene)
        self._warm_cache(scene)
        return scene

    def analyze_image_stream(self, image, on_partial=None, *, is_cancelled=None) -> SceneAnalysis:
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        img_bytes, mime_type = encode_image_for_vision(image)
        if not img_bytes:
            return SceneAnalysis()
        img_hash = hashlib.md5(img_bytes).hexdigest()
        cached = self._lookup_cached_scene(img_hash)
        if cached is not None:
            return cached
        if "_chat" in self.__dict__ or on_partial is None:
            return self.analyze_image(image, is_cancelled=is_cancelled)

        b64 = base64.b64encode(img_bytes).decode("ascii")
        payload = openai_chat_payload(
            self._model,
            [
                {"role": "system", "content": SYSTEM_INSTRUCTION},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": ONE_SHOT_VISION_PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{b64}"},
                        },
                    ],
                },
            ],
            temperature=0.2,
            max_completion_tokens=OPENAI_SCENE_MAX_COMPLETION_TOKENS,
            response_format=SCENE_RESPONSE_FORMAT,
        )
        payload["stream"] = True
        chunks: list[str] = []
        last_sent, last_trans = "", ""
        finish_reason = None
        done = False
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        try:
            with _open_openai_request(
                self._base_url, self._api_key, payload, self._timeout
            ) as resp:
                for raw_line in resp:
                    if is_cancelled is not None and is_cancelled():
                        return SceneAnalysis()
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        done = True
                        break
                    try:
                        obj = json.loads(data_str)
                        choice = (obj.get("choices") or [{}])[0]
                        finish_reason = choice.get("finish_reason") or finish_reason
                        delta_obj = choice.get("delta") or {}
                        if delta_obj.get("refusal"):
                            return SceneAnalysis()
                        delta = delta_obj.get("content") or ""
                    except (ValueError, AttributeError, IndexError, TypeError, RecursionError):
                        delta = ""
                    if delta:
                        chunks.append(delta)
                        sent, trans = extract_partial_scene("".join(chunks))
                        trans = strip_english_glosses(trans) if trans else ""
                        if (sent or trans) and (sent != last_sent or trans != last_trans):
                            last_sent, last_trans = sent, trans
                            on_partial(sent, trans)
        except Exception:
            if is_cancelled is not None and is_cancelled():
                return SceneAnalysis()
            raise

        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        if not done or finish_reason != "stop":
            return SceneAnalysis()
        raw = "".join(chunks).strip()
        if not raw:
            return SceneAnalysis()
        scene = parse_scene_json(raw, require_sentence=True)
        self._store_cached_scene(image, img_hash, scene)
        self._warm_cache(scene)
        return scene


class OpenAICompatExplainer(OpenAIExplainer):
    """세션 2 제거 예정 임시 호환 서브클래스 (luna_fallback=False 레거시 계약 격리)."""

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        timeout_sec: float | None = None,
        *,
        luna_fallback: bool = False,
    ):
        self._luna_fallback = luna_fallback
        if luna_fallback:
            super().__init__(
                api_key,
                base_url=OPENAI_API_BASE_URL,
                model=LUNA_FALLBACK_MODEL,
                timeout_sec=timeout_sec,
            )
        else:
            resolved_base_url = (
                base_url
                if base_url is not None
                else os.environ.get("OPENAI_BASE_URL", OPENAI_API_BASE_URL)
            )
            resolved_model = (model or "").strip() or get_openai_model()
            resolved_timeout = (
                float(timeout_sec)
                if (timeout_sec is not None and timeout_sec > 0)
                else (GEMINI_TIMEOUT_MS / 1000.0)
            )
            super().__init__(
                api_key,
                base_url=resolved_base_url,
                model=resolved_model,
                timeout_sec=resolved_timeout,
            )

    def _chat(
        self,
        messages: list[dict],
        json_mode: bool = False,
        *,
        is_cancelled=None,
        max_completion_tokens: int | None = None,
        response_format: dict | None = None,
        raise_on_truncated: bool = False,
    ) -> str:
        if self._luna_fallback:
            return super()._chat(
                messages,
                json_mode=json_mode,
                is_cancelled=is_cancelled,
                max_completion_tokens=max_completion_tokens,
                response_format=response_format,
                raise_on_truncated=raise_on_truncated,
            )
        if is_cancelled is not None and is_cancelled():
            return ""
        payload = openai_chat_payload(
            self._model,
            messages,
            temperature=0.2,
            luna_fallback=False,
        )
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        post_kwargs = {"raise_on_truncated": True} if raise_on_truncated else {}
        try:
            return post_openai_chat(
                self._base_url, self._api_key, payload, self._timeout, **post_kwargs
            )
        except urllib.error.HTTPError as e:
            if is_cancelled is not None and is_cancelled():
                return ""
            if json_mode and e.code == 400:
                payload.pop("response_format", None)
                return post_openai_chat(
                    self._base_url, self._api_key, payload, self._timeout, **post_kwargs
                )
            raise

    def analyze_image_stream(self, image, on_partial=None, *, is_cancelled=None) -> SceneAnalysis:
        if self._luna_fallback:
            return super().analyze_image_stream(
                image, on_partial=on_partial, is_cancelled=is_cancelled
            )
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        img_bytes, mime_type = encode_image_for_vision(image)
        if not img_bytes:
            return SceneAnalysis()
        img_hash = hashlib.md5(img_bytes).hexdigest()
        cached = self._lookup_cached_scene(img_hash)
        if cached is not None:
            return cached
        if "_chat" in self.__dict__ or on_partial is None:
            return self.analyze_image(image, is_cancelled=is_cancelled)

        b64 = base64.b64encode(img_bytes).decode("ascii")
        payload = openai_chat_payload(
            self._model,
            [
                {"role": "system", "content": SYSTEM_INSTRUCTION},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": ONE_SHOT_VISION_PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{b64}"},
                        },
                    ],
                },
            ],
            temperature=0.2,
            luna_fallback=False,
        )
        payload["stream"] = True
        payload["response_format"] = {"type": "json_object"}
        chunks: list[str] = []
        last_sent, last_trans = "", ""
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        try:
            with _open_openai_request(
                self._base_url, self._api_key, payload, self._timeout
            ) as resp:
                for raw_line in resp:
                    if is_cancelled is not None and is_cancelled():
                        return SceneAnalysis()
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        obj = json.loads(data_str)
                        choice = (obj.get("choices") or [{}])[0]
                        delta_obj = choice.get("delta") or {}
                        delta = delta_obj.get("content") or ""
                    except (ValueError, AttributeError, IndexError, TypeError, RecursionError):
                        delta = ""
                    if delta:
                        chunks.append(delta)
                        sent, trans = extract_partial_scene("".join(chunks))
                        trans = strip_english_glosses(trans) if trans else ""
                        if (sent or trans) and (sent != last_sent or trans != last_trans):
                            last_sent, last_trans = sent, trans
                            on_partial(sent, trans)
        except Exception as e:
            if is_cancelled is not None and is_cancelled():
                return SceneAnalysis()
            if isinstance(e, urllib.error.HTTPError):
                if e.code == 400 and not (_is_auth_error(e) or _is_quota_error(e)):
                    return self.analyze_image(image, is_cancelled=is_cancelled)
                raise
            if (
                isinstance(e, ValueError)
                or _is_quota_error(e)
                or _is_auth_error(e)
                or _is_timeout_or_network_error(e)
            ):
                raise
            return self.analyze_image(image, is_cancelled=is_cancelled)

        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()
        raw = "".join(chunks).strip()
        if not raw:
            return self.analyze_image(image, is_cancelled=is_cancelled)
        scene = parse_scene_json(raw, require_sentence=True)
        self._store_cached_scene(image, img_hash, scene)
        self._warm_cache(scene)
        return scene


class _SharedKeyState:
    """여러 GeminiKeyFallback 인스턴스(Explainer / Vision OCR) 간 쿨다운·인증실패 상태 공유."""

    def __init__(self):
        self.lock = threading.Lock()
        self.free_blocked_until: float = 0.0
        self.free_permanently_dead: bool = False


SHARED_GEMINI_KEY_STATE = _SharedKeyState()


class GeminiKeyFallback:
    """무료키 백엔드로 시도, 실패 시 쿨다운 동안 유료키로 전환 후 무료키 자동 복귀."""

    def __init__(
        self,
        free,
        paid,
        cooldown_sec: float = FREE_KEY_COOLDOWN_SEC,
        shared_state: _SharedKeyState | None = None,
        *,
        luna_fallback: bool = False,
    ):
        self._state = shared_state if shared_state is not None else _SharedKeyState()
        self._lock = self._state.lock
        self._free = free
        self._paid = paid
        self._cooldown_sec = max(0.0, float(cooldown_sec))
        self._luna_fallback = luna_fallback

    @property
    def _free_blocked_until(self) -> float:
        return self._state.free_blocked_until

    @_free_blocked_until.setter
    def _free_blocked_until(self, val: float) -> None:
        self._state.free_blocked_until = val

    @property
    def _free_permanently_dead(self) -> bool:
        return self._state.free_permanently_dead

    @_free_permanently_dead.setter
    def _free_permanently_dead(self, val: bool) -> None:
        self._state.free_permanently_dead = val

    @property
    def _active(self):
        with self._lock:
            if self._paid is None:
                return self._free
            if self._state.free_permanently_dead:
                return self._paid
            if time.monotonic() < self._state.free_blocked_until:
                return self._paid
            return self._free

    def run(self, fn, *, is_cancelled=None, can_fallback=None):
        if is_cancelled is not None and is_cancelled():
            return None
        with self._lock:
            use_paid = (self._paid is not None) and (
                self._state.free_permanently_dead
                or (time.monotonic() < self._state.free_blocked_until)
            )
        if use_paid:
            if is_cancelled is not None and is_cancelled():
                return None
            return fn(self._paid)

        try:
            return fn(self._free)
        except Exception as e:
            if (
                self._paid is None
                or (is_cancelled is not None and is_cancelled())
                or (can_fallback is not None and not can_fallback(e))
            ):
                raise
            if self._luna_fallback:
                reason = _gemini_luna_fallback_reason(e)
                if reason is None:
                    raise
                auth_failure = reason == "auth"
            else:
                auth_failure = _is_auth_error(e)
            with self._lock:
                if is_cancelled is not None and is_cancelled():
                    raise
                if auth_failure:
                    self._state.free_permanently_dead = True
                else:
                    self._state.free_blocked_until = time.monotonic() + self._cooldown_sec
                if self._luna_fallback:
                    status = getattr(e, "code", None)
                    duration = "앱 재시작까지" if auth_failure else f"{self._cooldown_sec:g}초간"
                    print(
                        f"Gemini → {LUNA_FALLBACK_MODEL} {duration} "
                        f"(reason={reason}, status={status if isinstance(status, int) else '-'})",
                        file=sys.stderr,
                    )
                elif auth_failure:
                    print(f"무료키 인증 오류({e}) → 유료키로 영구 전환", file=sys.stderr)
                else:
                    reason = "할당량 제한(429)" if _is_quota_error(e) else f"에러: {e}"
                    print(
                        f"무료키 실패({reason}) → {int(self._cooldown_sec)}초간 유료키로 전환",
                        file=sys.stderr,
                    )
            if is_cancelled is not None and is_cancelled():
                raise
            return fn(self._paid)


class GeminiFallbackExplainer(Explainer):
    """무료→유료 키 쿨다운 폴백을 적용한 설명기/분석기."""

    def __init__(
        self,
        free: Explainer,
        paid: Explainer,
        cooldown_sec: float = FREE_KEY_COOLDOWN_SEC,
        shared_state: _SharedKeyState | None = None,
        *,
        luna_fallback: bool = False,
    ):
        self._fb = GeminiKeyFallback(
            free,
            paid,
            cooldown_sec=cooldown_sec,
            shared_state=shared_state,
            luna_fallback=luna_fallback,
        )
        self._owned_persistent_cache: PersistentLLMCache | None = None

    def _attach_persistent_cache(self, cache: PersistentLLMCache) -> None:
        for child in (self._fb._free, self._fb._paid):
            if child is None:
                continue
            attach_fn = getattr(child, "_attach_persistent_cache", None)
            if callable(attach_fn):
                attach_fn(cache)

    def enable_persistent_cache(self, db_path: Path | str) -> PersistentLLMCache:
        if self._owned_persistent_cache is not None:
            try:
                self._owned_persistent_cache.close()
            except Exception:  # noqa: BLE001, S110
                pass
        cache = PersistentLLMCache(db_path)
        self._owned_persistent_cache = cache
        self._attach_persistent_cache(cache)
        return cache

    def close(self) -> None:
        cache = self._owned_persistent_cache
        self._owned_persistent_cache = None
        if cache is not None:
            try:
                cache.close()
            except Exception:  # noqa: BLE001, S110
                pass
        for child in (self._fb._free, self._fb._paid):
            if child is None:
                continue
            if cache is not None and getattr(child, "_persistent_cache", None) is cache:
                child._persistent_cache = None
            elif hasattr(child, "close"):
                try:
                    child.close()
                except Exception:  # noqa: BLE001, S110
                    pass

    def explain(self, word: str, sentence: str) -> str:
        return self._fb.run(lambda b: b.explain(word, sentence))

    def explain_detail(self, word: str, sentence: str) -> str:
        return self._fb.run(lambda b: b.explain_detail(word, sentence))

    def translate(self, sentence: str) -> str:
        return self._fb.run(lambda b: b.translate(sentence))

    def analyze_image(self, image, *, is_cancelled=None) -> SceneAnalysis:
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()

        def _call(b):
            if isinstance(b, Explainer):
                return b.analyze_image(image, is_cancelled=is_cancelled)
            return b.analyze_image(image)

        res = self._fb.run(_call, is_cancelled=is_cancelled)
        return res if res is not None else SceneAnalysis()

    def analyze_image_stream(self, image, on_partial=None, *, is_cancelled=None) -> SceneAnalysis:
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()

        free_partial_shown = False

        def _call(b):
            def _emit_partial(sentence, translation):
                nonlocal free_partial_shown
                if is_cancelled is not None and is_cancelled():
                    return
                if b is self._fb._free:
                    free_partial_shown = True
                elif free_partial_shown and not (sentence and translation):
                    return
                on_partial(sentence, translation)

            callback = (
                _emit_partial if self._fb._luna_fallback and on_partial is not None else on_partial
            )
            if isinstance(b, Explainer):
                return b.analyze_image_stream(
                    image, on_partial=callback, is_cancelled=is_cancelled
                )
            return b.analyze_image_stream(image, on_partial=callback)

        res = self._fb.run(_call, is_cancelled=is_cancelled)
        return res if res is not None else SceneAnalysis()

    def analyze_text(self, sentence: str, *, is_cancelled=None) -> SceneAnalysis:
        if is_cancelled is not None and is_cancelled():
            return SceneAnalysis()

        def _call(b):
            if _accepts_is_cancelled(b.analyze_text):
                return b.analyze_text(sentence, is_cancelled=is_cancelled)
            return b.analyze_text(sentence)

        res = self._fb.run(_call, is_cancelled=is_cancelled)
        return res if res is not None else SceneAnalysis()

    def prefetch_explanations(
        self, sentence: str, words: list[Morpheme], *, is_cancelled=None
    ) -> dict[str, str]:
        def _call(b):
            prefetch = b.prefetch_explanations
            if is_cancelled is not None and _accepts_is_cancelled(prefetch):
                return prefetch(sentence, words, is_cancelled=is_cancelled)
            return prefetch(sentence, words)

        return self._fb.run(_call, is_cancelled=is_cancelled) or {}

    def refine_words_batch(self, items: list[tuple[str, str]]) -> dict[str, RefinedEntry]:
        return self._fb.run(
            lambda b: b.refine_words_batch(items),
            can_fallback=lambda e: (
                not isinstance(e, ResponseTruncatedError)
                and (
                    _gemini_luna_fallback_reason(e) != "transient"
                    if self._fb._luna_fallback
                    else not _is_timeout_or_network_error(e)
                )
            ),
        )

    def get_cached_explanation(self, word: str, sentence: str) -> str | None:
        free_fn = getattr(self._fb._free, "get_cached_explanation", None)
        res = free_fn(word, sentence) if free_fn else None
        if not res and self._fb._paid:
            paid_fn = getattr(self._fb._paid, "get_cached_explanation", None)
            res = paid_fn(word, sentence) if paid_fn else None
        return res

    def get_cached_detail_explanation(self, word: str, sentence: str) -> str | None:
        free_fn = getattr(self._fb._free, "get_cached_detail_explanation", None)
        res = free_fn(word, sentence) if free_fn else None
        if not res and self._fb._paid:
            paid_fn = getattr(self._fb._paid, "get_cached_detail_explanation", None)
            res = paid_fn(word, sentence) if paid_fn else None
        return res


def _is_quota_error(e: Exception) -> bool:
    code = getattr(e, "code", None)
    msg = str(e).upper()
    return code == 429 or "429" in msg or "RESOURCE_EXHAUSTED" in msg or "RATE_LIMIT" in msg


def _is_auth_error(e: Exception) -> bool:
    code = getattr(e, "code", None)
    msg = str(e).upper()
    return code in (401, 403) or "API_KEY_INVALID" in msg or "PERMISSION_DENIED" in msg


_TRANSIENT_HTTP_CODES = (408, 500, 502, 503, 504)


def _gemini_luna_fallback_reason(error: Exception) -> str | None:
    code = getattr(error, "code", None)
    status = getattr(error, "status", None)
    if code in (401, 403) or status in ("UNAUTHENTICATED", "PERMISSION_DENIED"):
        return "auth"
    if code == 429 or status == "RESOURCE_EXHAUSTED":
        return "quota"
    if code == 400:
        # google.genai stores the response JSON in APIError.details.
        details = getattr(error, "details", None)
        if isinstance(details, dict):
            body = details.get("error", details)
            error_info = body.get("details") if isinstance(body, dict) else None
            if isinstance(error_info, list) and any(
                isinstance(info, dict) and info.get("reason") == "API_KEY_INVALID"
                for info in error_info
            ):
                return "auth"
    if code in _TRANSIENT_HTTP_CODES:
        return "transient"
    if code is not None:
        return None
    if isinstance(error, (TimeoutError, ConnectionError, urllib.error.URLError)):
        return "transient"
    for module_name in ("httpx", "httpx2"):
        transport = sys.modules.get(module_name)
        for name in ("TimeoutException", "NetworkError", "RemoteProtocolError", "ProxyError"):
            error_type = getattr(transport, name, None)
            if error_type is not None and isinstance(error, error_type):
                return "transient"
    return None


def _is_timeout_or_network_error(e: Exception) -> bool:
    if isinstance(e, urllib.error.HTTPError):
        return e.code in _TRANSIENT_HTTP_CODES
    if isinstance(e, (TimeoutError, ConnectionError, urllib.error.URLError)):
        return True
    # Gemini SDK releases use either httpx or httpx2. Inspect the loaded transports
    # so other backends do not need to import either optional client.
    for module_name in ("httpx", "httpx2"):
        transport_error = getattr(sys.modules.get(module_name), "TransportError", None)
        if transport_error is not None and isinstance(e, transport_error):
            return True
    code = getattr(e, "code", None)
    if code in _TRANSIENT_HTTP_CODES:
        return True
    msg = str(e).upper()
    return any(
        tok in msg
        for tok in ("TIMED OUT", "TIMEOUT", "CONNECTION", "UNAVAILABLE", "503", "502", "504")
    )


def build_explainer() -> Explainer | None:
    """환경변수의 키로 Explainer 구성 (Gemini 우선 또는 LLM_BACKEND 설정에 따름)."""

    def _make_gemini(key: str | None) -> GeminiExplainer | None:
        if not key or not key.strip():
            return None
        try:
            return GeminiExplainer(key.strip())
        except Exception as e:  # noqa: BLE001 — missing or unusable SDKs allow backend fallback
            print(f"Gemini 초기화 실패: {e}", file=sys.stderr)
            return None

    def _make_openai(key: str | None) -> OpenAICompatExplainer | None:
        if not key or not key.strip():
            return None
        try:
            return OpenAICompatExplainer(key.strip())
        except ValueError as e:
            print(f"OpenAI 호환 백엔드 초기화 실패: {e}", file=sys.stderr)
            return None

    backend_pref = get_llm_backend()
    gemini_free = _make_gemini(os.environ.get("GEMINI_API_KEY"))
    if gemini_free is not None and (luna_key := get_luna_fallback_key(backend_pref)):
        return GeminiFallbackExplainer(
            gemini_free,
            OpenAICompatExplainer(luna_key, luna_fallback=True),
            shared_state=SHARED_GEMINI_KEY_STATE,
            luna_fallback=True,
        )
    gemini_paid = _make_gemini(os.environ.get("GEMINI_API_KEY_PAID"))
    gemini_exp: Explainer | None = (
        GeminiFallbackExplainer(
            gemini_free, gemini_paid, shared_state=SHARED_GEMINI_KEY_STATE
        )
        if (gemini_free and gemini_paid)
        else (gemini_free or gemini_paid)
    )
    openai_exp = _make_openai(os.environ.get("OPENAI_API_KEY"))

    if backend_pref == "openai":
        return openai_exp or gemini_exp
    if backend_pref == "gemini":
        return gemini_exp or openai_exp

    if gemini_exp and openai_exp:
        return GeminiFallbackExplainer(gemini_exp, openai_exp)
    return gemini_exp or openai_exp
