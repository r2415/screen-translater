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
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from config import (
    APP_DIR,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_REFINE_MODEL,
    DEFAULT_OPENAI_MODEL,
    FREE_KEY_COOLDOWN_SEC,
    GEMINI_TIMEOUT_MS,
    LLM_BACKEND,
    LOCAL_LLM_BASE_URL,
    LOCAL_TONE_MODE,
    LOCAL_TRANSLATE_MODEL,
    LOCAL_TRANSLATE_TIMEOUT_SEC,
    QUALITY_GATE_ENABLED,
    TRANSLATION_PROVIDER,
    VALID_VISION_MEDIA_RESOLUTIONS,
    VISION_MAX_DIM,
    VISION_MEDIA_RESOLUTION,
    VISION_WEBP_QUALITY,
)
from morph.tokenizer import Morpheme, is_punct_token, to_hiragana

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

CACHE_SCHEMA_VERSION = "v2"

ONE_SHOT_SCENE_SCHEMA = {
    "type": "object",
    "properties": {
        "sentence": {"type": "string"},
        "translation": {"type": "string"},
    },
    "required": ["sentence", "translation"],
}

ONE_SHOT_VISION_PROMPT = (
    "이미지에 보이는 일본어 텍스트를 전사하고 한국어로 번역해 JSON으로 답해줘.\n"
    "규칙:\n"
    "1. 세로쓰기 일본어는 가장 오른쪽 열부터 왼쪽 열 순서로, 각 열은 위에서 아래로 전사하며 작은 후리가나(루비)는 본문 전사에서 제외한다.\n"
    "2. 언어 제한: 모든 번역은 반드시 일본어·한국어만 사용하라. 영어 단어·영문 사전 뜻·괄호 영문 병기·로마자는 절대 출력하지 마라.\n"
    "3. sentence: 이미지의 일본어 원문 그대로 전사 (한 문장이 여러 줄로 접혀 있으면 한 줄로 잇고, 서로 다른 대사·말풍선만 \\n 구분).\n"
    "4. translation: 문맥에 맞는 자연스러운 한국어 번역 (영어 병기·강조 기호 없이).\n"
    "일본어 텍스트가 없으면 sentence, translation 모두 빈 문자열로 반환.\n"
    '출력 JSON 형식: {"sentence":"...","translation":"..."}'
)

ONE_SHOT_TEXT_PROMPT = (
    "다음 일본어 문장을 자연스러운 한국어로 번역해 JSON으로 답해줘.\n"
    "규칙:\n"
    "1. 언어 제한: 번역은 반드시 일본어·한국어만 사용하고, 영어 단어·영문 사전 뜻·괄호 영문 병기·로마자는 절대 쓰지 마라.\n"
    "2. sentence: 입력 일본어 문장 원문 그대로 유지.\n"
    "3. translation: 문맥에 맞는 자연스러운 한국어 번역 (영어 병기·강조 기호 없이).\n"
    '출력 JSON 형식: {{"sentence":"...","translation":"..."}}\n'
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
_CHAR_REPEAT_RE = re.compile(r"([^\d\s])\1{4,}", re.DOTALL)
_PHRASE_REPEAT_RE = re.compile(
    r"(.{2,80}?)(?:[ \t\r\n、。！？,.!?]*\1){3,}",
    re.DOTALL,
)
_NON_REPEAT_GUARD_CHARS = set(" \t\r\n、。！？,.!?…―─-")


def sanitize_repetition_loop(text: str) -> str:
    """VLM 반복 루프(2자 이상 구절 4회 이상 또는 동일 문자 5회 이상 연속 반복)를 절단한다.

    일본어 의성어·의태어(わくわく, どんどん, あああ 등 2~3회 정상 반복)와 숫자·공백·구두점만의 반복은 유지한다.
    """
    if not text:
        return ""
    cleaned = _CHAR_REPEAT_RE.sub(r"\1\1\1", str(text))

    def _phrase_repl(match: re.Match[str]) -> str:
        phrase = match.group(1)
        if all(ch.isdigit() or ch in _NON_REPEAT_GUARD_CHARS for ch in phrase):
            return match.group(0)
        return phrase

    cleaned = _PHRASE_REPEAT_RE.sub(_phrase_repl, cleaned)
    return cleaned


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

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)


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
    except Exception:
        return 0


def hamming_distance(a: int, b: int) -> int:
    """두 정수 해시 간의 해밍 거리."""
    return (int(a) ^ int(b)).bit_count()


def encode_image_for_vision(
    image,
    max_dim: int = VISION_MAX_DIM,
    webp_quality: int = VISION_WEBP_QUALITY,
) -> tuple[bytes, str]:
    """이미지를 비전 API 전송용으로 최적화(2x 업스케일 없이 크롭 원본 유지 + 긴 변 제한 + WebP 인코딩)."""
    from PIL import Image as PILImage
    from ocr.preprocess import prepare_ocr_image

    if isinstance(image, str):
        image = PILImage.open(image)
    img = prepare_ocr_image(image, for_vlm=True)
    w, h = img.size
    if w <= 0 or h <= 0:
        return b"", "image/png"
    # 작은 대사창/말풍선 캡처는 고품질 WebP(Q92) 적용 (VLM 경로에서는 2x 업스케일/필터 미적용)
    if max(w, h) < 400:
        webp_quality = max(webp_quality, 92)
    if max_dim > 0 and max(w, h) > max_dim:
        scale = max_dim / float(max(w, h))
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        resample = getattr(PILImage, "Resampling", PILImage).LANCZOS
        img = img.resize((new_w, new_h), resample)

    buf = io.BytesIO()
    try:
        img.save(buf, format="WEBP", quality=webp_quality)
        return buf.getvalue(), "image/webp"
    except Exception:
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue(), "image/png"


def post_openai_chat(
    base_url: str,
    api_key: str,
    payload: dict,
    timeout: float,
) -> str:
    """OpenAI 호환 /chat/completions HTTP POST 공통 헬퍼."""
    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "screen-translater/2.0",
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp_obj = json.loads(resp.read().decode("utf-8"))
    choices = resp_obj.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    return (msg.get("content") or "").strip()


def _extract_json_string_field_with_state(
    raw: str,
    field: str,
    allow_partial: bool = False,
) -> tuple[str, bool]:
    pat = re.compile(rf'"{re.escape(field)}"\s*:\s*"((?:\\.|[^"\\])*)("?)', re.DOTALL)
    m = pat.search(raw)
    if not m:
        return "", False
    val, closed = m.group(1), bool(m.group(2))
    if not closed and not allow_partial:
        return "", False
    if val.endswith("\\"):
        val = val[:-1]
    try:
        return json.loads(f'"{val}"').replace("\\n", "\n").strip(), closed
    except Exception:
        return val.replace("\\n", "\n").strip(), closed


def _extract_json_string_field(raw: str, field: str, allow_partial: bool = False) -> str:
    val, _ = _extract_json_string_field_with_state(raw, field, allow_partial=allow_partial)
    return val


def extract_partial_scene_state(raw: str) -> tuple[str, str, bool]:
    """스트리밍 중인 JSON에서 (sentence, translation, sentence_done)을 조기 추출."""
    if not raw:
        return "", "", False
    raw_sent, sentence_done = _extract_json_string_field_with_state(
        raw, "sentence", allow_partial=False
    )
    sentence = sanitize_repetition_loop(raw_sent) if sentence_done else ""
    raw_trans, _ = _extract_json_string_field_with_state(
        raw, "translation", allow_partial=True
    )
    translation = sanitize_repetition_loop(raw_trans) if raw_trans else ""
    return sentence, translation, sentence_done


def extract_partial_scene(raw: str) -> tuple[str, str]:
    """스트리밍 중인 미완성 JSON에서 원문(sentence)과 번역(translation)을 조기 추출."""
    sentence, translation, _ = extract_partial_scene_state(raw)
    return sentence, translation


def _emit_partial(on_partial, sent: str, trans: str, sent_done: bool) -> None:
    if on_partial is None:
        return
    try:
        sig = inspect.signature(on_partial)
        params = list(sig.parameters.values())
        accepts_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        pos_count = sum(
            1
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
        if accepts_varargs or pos_count >= 3:
            on_partial(sent, trans, sent_done)
            return
    except (TypeError, ValueError):
        pass
    on_partial(sent, trans)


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
    except Exception:
        pass

    # 주석(//, /* */) 및 trailing comma 제거 방어 처리
    cleaned = re.sub(r"//.*$", "", text, flags=re.MULTILINE)
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass

    for candidate in (text, cleaned):
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(candidate[start : end + 1])
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass
    return None


def parse_scene_json(raw: str, fallback_sentence: str = "") -> SceneAnalysis:
    """원샷 JSON 문자열을 SceneAnalysis 로 파싱. 깨진 응답이어도 안전하게 복구."""
    data = _extract_json_dict(raw)
    if data is None:
        cleaned = (raw or "").strip()
        if fallback_sentence:
            return SceneAnalysis(
                sentence=fallback_sentence,
                translation=sanitize_repetition_loop(strip_english_glosses(cleaned)),
                morphs=[],
            )
        return SceneAnalysis(sentence=sanitize_repetition_loop(cleaned), translation="", morphs=[])

    raw_sentence = str(data.get("sentence") or fallback_sentence or "").replace("\\n", "\n").strip()
    lines = [ln.strip() for ln in raw_sentence.splitlines() if ln.strip()]
    sentence = sanitize_repetition_loop("\n".join(lines))
    translation = sanitize_repetition_loop(
        strip_english_glosses(
            str(data.get("translation") or "").replace("\\n", "\n")
        ).strip()
    )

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
            jlpt_raw = str(item.get("j") or item.get("jlpt") or "").strip().upper()
            jlpt = jlpt_raw if jlpt_raw in ("N1", "N2", "N3", "N4", "N5", "기타") else (jlpt_raw if jlpt_raw else "")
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
            jlpt = str(val.get("jlpt") or "").strip().upper() or "기타"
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
    if len(surf) == 1 and (pos == "助詞" or pos.startswith("助詞") or surf in _SINGLE_CHAR_PARTICLES):
        return True
    return False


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


def _extract_context_meta(narrative_context) -> tuple[str, str]:
    """NarrativeContext(또는 dict/str)에서 (context_signature, formatted_prompt) 안전 추출."""
    if narrative_context is None:
        return "", ""
    if isinstance(narrative_context, str):
        txt = narrative_context.strip()
        if not txt:
            return "", ""
        return hashlib.sha256(txt.encode("utf-8")).hexdigest()[:12], txt
    if isinstance(narrative_context, dict):
        sig = str(narrative_context.get("context_signature") or "").strip()
        prompt = str(narrative_context.get("formatted_prompt") or "").strip()
        if prompt and not sig:
            sig = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]
        return sig, prompt
    sig = str(getattr(narrative_context, "context_signature", "") or "").strip()
    prompt = str(getattr(narrative_context, "formatted_prompt", "") or "").strip()
    if prompt and not sig:
        sig = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]
    return sig, prompt


def _inject_narrative_context(prompt: str, narrative_context) -> str:
    """번역/원샷 프롬프트 상단에 압축된 서사 문맥 블록을 주입."""
    _, block = _extract_context_meta(narrative_context)
    if not block:
        return prompt
    return f"{block}\n\n{prompt}"


def _build_translate_cache_key(
    sentence: str, narrative_context=None, *, namespace: str = ""
) -> str:
    sig, _ = _extract_context_meta(narrative_context)
    ns = (namespace or "").strip()
    prefix = f"tr:{ns}:" if ns else "tr:"
    return f"{prefix}{sig}:{sentence}" if sig else f"{prefix}{sentence}"


def _build_scene_cache_key(sentence: str, narrative_context=None) -> str:
    sig, _ = _extract_context_meta(narrative_context)
    if sig:
        return f"scene:{CACHE_SCHEMA_VERSION}:{sig}:{sentence}"
    return f"scene:{CACHE_SCHEMA_VERSION}:{sentence}"


class Explainer(ABC):
    @abstractmethod
    def explain(self, word: str, sentence: str) -> str: ...

    def explain_detail(self, word: str, sentence: str) -> str:
        """단어의 핵심 뜻 + 문맥 뉘앙스 + 한자 훈음/음독/훈독을 포함한 상세 설명 반환."""
        return self.explain(word, sentence)

    @abstractmethod
    def translate(self, sentence: str, *, narrative_context=None) -> str: ...

    def analyze_image(
        self, image, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        """캡처 이미지 → 원문 + 한국어 번역 + 단어 분석 (원샷). 미지원 백엔드는 NotImplementedError."""
        raise NotImplementedError

    def analyze_image_stream(
        self,
        image,
        on_partial=None,
        *,
        bypass_cache: bool = False,
        narrative_context=None,
    ) -> SceneAnalysis:
        """스트리밍 원샷 분석: 원문/번역 조기 콜백 후 최종 SceneAnalysis 반환."""
        kwargs: dict = {}
        if bypass_cache:
            kwargs["bypass_cache"] = True
        if narrative_context is not None:
            kwargs["narrative_context"] = narrative_context
        return self.analyze_image(image, **kwargs)

    def analyze_text(
        self, sentence: str, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        """일본어 문장 텍스트 → 한국어 번역 + 단어 분석 (원샷)."""
        raise NotImplementedError

    def prefetch_explanations(self, sentence: str, words: list[Morpheme]) -> dict[str, str]:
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
    payload: dict = {
        "sentence": scene.sentence,
        "translation": scene.translation,
    }
    if scene.morphs:
        payload["words"] = [
            {
                "s": m.surface,
                "l": m.lemma,
                "r": m.reading,
                "p": m.pos,
                "m": getattr(m, "meaning", ""),
                "j": getattr(m, "jlpt", ""),
            }
            for m in scene.morphs
        ]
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

    def delete_text(self, key: str) -> None:
        if not key:
            return
        with self._lock:
            self._conn.execute("DELETE FROM text_cache WHERE key=?", (key,))
            self._conn.commit()

    def get_scene(
        self,
        img_hash: str,
        dhash: int | None = None,
        max_dist: int = 0,
    ) -> SceneAnalysis | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT raw_json FROM image_cache WHERE img_hash=?", (img_hash,)
            ).fetchone()
            if row and row["raw_json"]:
                return parse_scene_json(str(row["raw_json"]))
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


class _CachedTextExplainer(Explainer):
    """Gemini / OpenAI 호환 백엔드 공통 캐시·프롬프트·분석 로직."""

    def __init__(self):
        self._text_cache = _LRUCache(256)
        self._image_cache = _LRUCache(64)
        self._persistent_cache: PersistentLLMCache | None = None

    def enable_persistent_cache(self, db_path: Path | str) -> PersistentLLMCache:
        self._persistent_cache = PersistentLLMCache(db_path)
        return self._persistent_cache

    def _lookup_cached_scene(
        self, image, img_hash: str, *, narrative_context=None
    ) -> tuple[SceneAnalysis | None, int]:
        cached = self._image_cache.get(img_hash)
        if isinstance(cached, SceneAnalysis):
            return cached, 0
        if self._persistent_cache is not None:
            persisted = self._persistent_cache.get_scene(img_hash)
            if persisted is not None and (persisted.sentence or persisted.translation):
                self._image_cache.put(img_hash, persisted)
                self._warm_cache(persisted, narrative_context=narrative_context)
                return persisted, 0
        return None, 0

    def _prepare_vision_cache(
        self, image, bypass_cache: bool, narrative_context=None
    ) -> tuple[bytes, str, str, SceneAnalysis | None]:
        img_bytes, mime_type = encode_image_for_vision(image)
        res_lvl = resolve_vision_media_resolution()
        ctx_sig, _ = _extract_context_meta(narrative_context)
        digest = hashlib.md5(img_bytes).hexdigest()
        img_hash = (
            f"{CACHE_SCHEMA_VERSION}:{res_lvl}:{ctx_sig}:{digest}"
            if ctx_sig
            else f"{CACHE_SCHEMA_VERSION}:{res_lvl}:{digest}"
        )
        if not bypass_cache:
            cached, _ = self._lookup_cached_scene(
                image, img_hash, narrative_context=narrative_context
            )
            if cached is not None:
                return img_bytes, mime_type, img_hash, cached
        return img_bytes, mime_type, img_hash, None

    def _store_cached_scene(self, img_hash: str, dhash: int, scene: SceneAnalysis) -> None:
        if not (scene.sentence or scene.translation):
            return
        self._image_cache.put(img_hash, scene)
        if self._persistent_cache is not None:
            self._persistent_cache.put_scene(img_hash, dhash, scene)

    def _invalidate_detail_cache(self, scene: SceneAnalysis) -> None:
        if not scene.sentence:
            return
        for m in scene.morphs:
            for word in dict.fromkeys(w for w in (m.lemma, m.surface) if w):
                d_key = f"detail:{word}|{scene.sentence}"
                self._text_cache.delete(d_key)
                if self._persistent_cache is not None:
                    self._persistent_cache.delete_text(d_key)

    def _finalize_vision_scene(
        self,
        img_hash: str,
        scene: SceneAnalysis,
        bypass_cache: bool,
        narrative_context=None,
    ) -> SceneAnalysis:
        if bypass_cache:
            self._invalidate_detail_cache(scene)
        self._store_cached_scene(img_hash, 0, scene)
        self._warm_cache(scene, narrative_context=narrative_context)
        return scene

    @abstractmethod
    def _call_text_llm(self, prompt: str, json_mode: bool = False) -> str: ...

    def _call_refine_llm(self, prompt: str, json_mode: bool = True) -> str:
        return self._call_text_llm(prompt, json_mode=json_mode)

    def _get_cached_text(self, key: str) -> str | None:
        cached = self._text_cache.get(key)
        if isinstance(cached, str) and cached:
            return cached
        if self._persistent_cache is not None:
            persisted = self._persistent_cache.get_text(key)
            if persisted:
                self._text_cache.put(key, persisted)
                return persisted
        return None

    def _put_cached_text(self, key: str, value: str) -> None:
        if not value:
            return
        self._text_cache.put(key, value)
        if self._persistent_cache is not None:
            self._persistent_cache.put_text(key, value)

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

    def translate(self, sentence: str, *, narrative_context=None) -> str:
        cache_key = _build_translate_cache_key(sentence, narrative_context)
        cached = self._get_cached_text(cache_key)
        if cached:
            return cached
        prompt = _inject_narrative_context(
            TRANSLATE_PROMPT.format(sentence=sentence), narrative_context
        )
        res = sanitize_repetition_loop(
            strip_english_glosses(
                self._call_text_llm(prompt, json_mode=False)
            )
        )
        self._put_cached_text(cache_key, res)
        return res

    def get_cached_explanation(self, word: str, sentence: str) -> str | None:
        return self._get_cached_text(f"exp:{word}|{sentence}")

    def get_cached_detail_explanation(self, word: str, sentence: str) -> str | None:
        return self._get_cached_text(f"detail:{word}|{sentence}")

    def prefetch_explanations(self, sentence: str, words: list[Morpheme]) -> dict[str, str]:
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
            raw = self._call_text_llm(prompt, json_mode=True)
            data = _extract_json_dict(raw) or {}
        except Exception:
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
            raw = self._call_refine_llm(prompt, json_mode=True)
            return parse_refine_json(raw)
        except Exception as e:
            if _is_quota_error(e) or _is_auth_error(e):
                raise
            return {}

    def _call_one_shot_text_llm(self, prompt: str) -> str:
        return self._call_text_llm(prompt, json_mode=True)

    def analyze_text(
        self, sentence: str, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        sentence = (sentence or "").strip()
        if not sentence:
            return SceneAnalysis()
        cache_key = _build_scene_cache_key(sentence, narrative_context)
        if not bypass_cache:
            cached = self._text_cache.get(cache_key)
            if isinstance(cached, SceneAnalysis):
                return cached
        prompt = _inject_narrative_context(
            ONE_SHOT_TEXT_PROMPT.format(sentence=sentence), narrative_context
        )
        raw = self._call_one_shot_text_llm(prompt)
        scene = parse_scene_json(raw, fallback_sentence=sentence)
        if bypass_cache:
            self._invalidate_detail_cache(scene)
        if scene.translation or scene.morphs:
            self._text_cache.put(cache_key, scene)
            self._warm_cache(scene, narrative_context=narrative_context)
        return scene

    def _warm_cache(self, scene: SceneAnalysis, narrative_context=None) -> None:
        if not scene.sentence:
            return
        if scene.translation:
            tr_key = _build_translate_cache_key(scene.sentence, narrative_context)
            self._text_cache.put(tr_key, scene.translation)
            if self._persistent_cache is not None:
                self._persistent_cache.put_text(tr_key, scene.translation)
        for m in scene.morphs:
            if m.meaning:
                k1 = f"exp:{m.lemma}|{scene.sentence}"
                k2 = f"exp:{m.surface}|{scene.sentence}"
                self._text_cache.put(k1, m.meaning)
                self._text_cache.put(k2, m.meaning)
                if self._persistent_cache is not None:
                    self._persistent_cache.put_text(k1, m.meaning)
                    self._persistent_cache.put_text(k2, m.meaning)


_MEDIA_RESOLUTION_ENUM_NAMES = {
    "low": "MEDIA_RESOLUTION_LOW",
    "medium": "MEDIA_RESOLUTION_MEDIUM",
    "high": "MEDIA_RESOLUTION_HIGH",
}


def resolve_vision_media_resolution(resolution: str | None = None) -> str:
    raw = (
        resolution
        if resolution is not None
        else os.environ.get("VISION_MEDIA_RESOLUTION", VISION_MEDIA_RESOLUTION)
    )
    val = str(raw or "").strip().lower()
    if val in VALID_VISION_MEDIA_RESOLUTIONS:
        return val
    return VISION_MEDIA_RESOLUTION if VISION_MEDIA_RESOLUTION in VALID_VISION_MEDIA_RESOLUTIONS else "medium"


def _resolve_sdk_media_resolution(types_mod, resolution: str):
    enum_name = _MEDIA_RESOLUTION_ENUM_NAMES[resolution]
    part_res_cls = getattr(types_mod, "PartMediaResolution", None)
    if part_res_cls is not None:
        level_enum = getattr(types_mod, "PartMediaResolutionLevel", None)
        level_val = getattr(level_enum, enum_name, enum_name) if level_enum is not None else enum_name
        try:
            return part_res_cls(level=level_val)
        except Exception:
            pass
    media_res_enum = getattr(types_mod, "MediaResolution", None)
    if media_res_enum is not None and hasattr(media_res_enum, enum_name):
        return getattr(media_res_enum, enum_name)
    return enum_name


def build_gemini_image_part(
    types_mod,
    img_bytes: bytes,
    mime_type: str,
    resolution: str | None = None,
):
    """Gemini 비전 이미지 파트 생성 + media_resolution 적용 (테스트 스텁 하위 호환)."""
    res_key = resolve_vision_media_resolution(resolution)
    res_obj = _resolve_sdk_media_resolution(types_mod, res_key)

    from_bytes = types_mod.Part.from_bytes
    supports_media_res = False
    try:
        sig = inspect.signature(from_bytes)
        supports_media_res = (
            "media_resolution" in sig.parameters
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        )
    except (TypeError, ValueError):
        supports_media_res = True

    if supports_media_res:
        try:
            return from_bytes(data=img_bytes, mime_type=mime_type, media_resolution=res_obj)
        except (TypeError, ValueError):
            pass

    blob_cls = getattr(types_mod, "Blob", None)
    if blob_cls is not None and callable(getattr(types_mod, "Part", None)):
        try:
            part_sig = inspect.signature(types_mod.Part)
            if "inline_data" in part_sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in part_sig.parameters.values()
            ):
                return types_mod.Part(
                    inline_data=blob_cls(data=img_bytes, mime_type=mime_type),
                    media_resolution=res_obj,
                )
        except Exception:
            pass

    return from_bytes(data=img_bytes, mime_type=mime_type)


def build_gemini_config(
    types_mod,
    target_model: str,
    *,
    system_instruction: str | None = SYSTEM_INSTRUCTION,
    json_mode: bool = False,
    response_json_schema: dict | None = None,
):
    """Gemini 3.5+ 규격 GenerateContentConfig 생성 (폐기 파라미터 미포함)."""
    model_l = str(target_model or "").strip().lower()
    thinking_level = "low" if model_l.startswith("gemini-4") else "minimal"

    thinking_cls = getattr(types_mod, "ThinkingConfig", None)
    if thinking_cls is not None:
        try:
            thinking_cfg = thinking_cls(thinking_level=thinking_level)
        except (TypeError, ValueError):
            thinking_cfg = {"thinking_level": thinking_level}
    else:
        thinking_cfg = {"thinking_level": thinking_level}

    kwargs: dict = {"thinking_config": thinking_cfg}
    if system_instruction is not None:
        kwargs["system_instruction"] = system_instruction
    if json_mode:
        kwargs["response_mime_type"] = "application/json"
        if response_json_schema is not None:
            kwargs["response_json_schema"] = response_json_schema

    try:
        return types_mod.GenerateContentConfig(**kwargs)
    except (TypeError, ValueError):
        if "response_json_schema" in kwargs:
            schema = kwargs.pop("response_json_schema")
            kwargs["response_schema"] = schema
            return types_mod.GenerateContentConfig(**kwargs)
        raise


class GeminiExplainer(_CachedTextExplainer):
    def __init__(
        self,
        api_key: str,
        model: str | None = None,
        vision_model: str | None = None,
        refine_model: str | None = None,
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
        self._refine_model = (
            refine_model
            or os.environ.get("GEMINI_REFINE_MODEL", "").strip()
            or DEFAULT_GEMINI_REFINE_MODEL
        )

    def _call_text_llm(self, prompt: str, json_mode: bool = False) -> str:
        return self._gen(prompt, json_mode=json_mode)

    def _call_one_shot_text_llm(self, prompt: str) -> str:
        if "_call_text_llm" in self.__dict__:
            return self._call_text_llm(prompt, json_mode=True)
        return self._gen(prompt, json_mode=True, response_json_schema=ONE_SHOT_SCENE_SCHEMA)

    def _call_refine_llm(self, prompt: str, json_mode: bool = True) -> str:
        return self._gen(prompt, model=self._refine_model, json_mode=json_mode)

    def _gen(
        self,
        contents,
        model: str | None = None,
        json_mode: bool = False,
        response_json_schema: dict | None = None,
    ) -> str:
        from google.genai import types

        target_model = model or self._model
        if json_mode:
            try:
                cfg = build_gemini_config(
                    types,
                    target_model,
                    system_instruction=SYSTEM_INSTRUCTION,
                    json_mode=True,
                    response_json_schema=response_json_schema,
                )
                r = self._client.models.generate_content(
                    model=target_model, contents=contents, config=cfg
                )
                return (r.text or "").strip()
            except Exception as e:
                if _is_quota_error(e) or _is_auth_error(e):
                    raise
        cfg = build_gemini_config(
            types,
            target_model,
            system_instruction=SYSTEM_INSTRUCTION,
            json_mode=False,
        )
        r = self._client.models.generate_content(
            model=target_model, contents=contents, config=cfg
        )
        return (r.text or "").strip()

    def analyze_image(
        self, image, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        from google.genai import types

        img_bytes, mime_type, img_hash, cached = self._prepare_vision_cache(
            image, bypass_cache, narrative_context=narrative_context
        )
        if cached is not None:
            return cached

        part = build_gemini_image_part(types, img_bytes, mime_type)
        prompt = _inject_narrative_context(ONE_SHOT_VISION_PROMPT, narrative_context)
        raw = self._gen(
            [prompt, part],
            model=self._vision_model,
            json_mode=True,
            response_json_schema=ONE_SHOT_SCENE_SCHEMA,
        )
        return self._finalize_vision_scene(
            img_hash,
            parse_scene_json(raw),
            bypass_cache,
            narrative_context=narrative_context,
        )

    def analyze_image_stream(
        self,
        image,
        on_partial=None,
        *,
        bypass_cache: bool = False,
        narrative_context=None,
    ) -> SceneAnalysis:
        from google.genai import types

        img_bytes, mime_type, img_hash, cached = self._prepare_vision_cache(
            image, bypass_cache, narrative_context=narrative_context
        )
        if cached is not None:
            return cached

        # 테스트 등에서 _gen을 직접 목킹했거나 스트림 API가 없으면 기존 analyze_image 사용
        stream_fn = getattr(self._client.models, "generate_content_stream", None)
        if "_gen" in self.__dict__ or not callable(stream_fn):
            return self.analyze_image(
                image, bypass_cache=bypass_cache, narrative_context=narrative_context
            )

        part = build_gemini_image_part(types, img_bytes, mime_type)
        prompt = _inject_narrative_context(ONE_SHOT_VISION_PROMPT, narrative_context)
        cfg = build_gemini_config(
            types,
            self._vision_model,
            system_instruction=SYSTEM_INSTRUCTION,
            json_mode=True,
            response_json_schema=ONE_SHOT_SCENE_SCHEMA,
        )
        chunks: list[str] = []
        last_sent, last_trans, last_done = "", "", False
        try:
            for chunk in stream_fn(
                model=self._vision_model,
                contents=[prompt, part],
                config=cfg,
            ):
                txt = getattr(chunk, "text", None) or ""
                if not txt:
                    continue
                chunks.append(txt)
                if on_partial is not None:
                    sent, trans, sent_done = extract_partial_scene_state("".join(chunks))
                    trans = strip_english_glosses(trans) if trans else ""
                    if (sent or trans or sent_done) and (
                        (sent, trans, sent_done) != (last_sent, last_trans, last_done)
                    ):
                        last_sent, last_trans, last_done = sent, trans, sent_done
                        _emit_partial(on_partial, sent, trans, sent_done)
        except Exception as e:
            if _is_quota_error(e) or _is_auth_error(e):
                raise
            return self.analyze_image(
                image, bypass_cache=bypass_cache, narrative_context=narrative_context
            )

        raw = "".join(chunks).strip()
        if not raw:
            return self.analyze_image(
                image, bypass_cache=bypass_cache, narrative_context=narrative_context
            )
        return self._finalize_vision_scene(
            img_hash,
            parse_scene_json(raw),
            bypass_cache,
            narrative_context=narrative_context,
        )


class OpenAICompatExplainer(_CachedTextExplainer):
    """OpenAI 호환 API 백엔드 (gpt-5.4-nano, Groq qwen/qwen3.8-27b, DeepSeek, Ollama 등)."""

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        refine_model: str | None = None,
        timeout_sec: float | None = None,
    ):
        super().__init__()
        self._api_key = api_key.strip()
        self._base_url = (
            base_url
            or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
        ).strip().rstrip("/")
        self._model = (
            model
            or os.environ.get("OPENAI_MODEL", "").strip()
            or DEFAULT_OPENAI_MODEL
        )
        self._refine_model = (
            refine_model
            or os.environ.get("OPENAI_REFINE_MODEL", "").strip()
            or self._model
        )
        self._timeout = timeout_sec or (GEMINI_TIMEOUT_MS / 1000.0)

    def _call_text_llm(self, prompt: str, json_mode: bool = False) -> str:
        return self._chat(
            [
                {"role": "system", "content": SYSTEM_INSTRUCTION},
                {"role": "user", "content": prompt},
            ],
            json_mode=json_mode,
        )

    def _call_refine_llm(self, prompt: str, json_mode: bool = True) -> str:
        messages = [
            {"role": "system", "content": SYSTEM_INSTRUCTION},
            {"role": "user", "content": prompt},
        ]
        if self._refine_model != self._model:
            return self._chat(messages, json_mode=json_mode, model=self._refine_model)
        return self._chat(messages, json_mode=json_mode)

    def _chat(self, messages: list[dict], json_mode: bool = False, model: str | None = None) -> str:
        payload: dict = {
            "model": model or self._model,
            "messages": messages,
            "temperature": 0.2,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        try:
            return post_openai_chat(self._base_url, self._api_key, payload, self._timeout)
        except urllib.error.HTTPError as e:
            if json_mode and e.code == 400:
                payload.pop("response_format", None)
                return post_openai_chat(self._base_url, self._api_key, payload, self._timeout)
            raise

    def analyze_image(
        self, image, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        img_bytes, mime_type, img_hash, cached = self._prepare_vision_cache(
            image, bypass_cache, narrative_context=narrative_context
        )
        if cached is not None:
            return cached

        b64 = base64.b64encode(img_bytes).decode("ascii")
        prompt = _inject_narrative_context(ONE_SHOT_VISION_PROMPT, narrative_context)
        messages = [
            {"role": "system", "content": SYSTEM_INSTRUCTION},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime_type};base64,{b64}"},
                    },
                ],
            },
        ]
        raw = self._chat(messages, json_mode=True)
        return self._finalize_vision_scene(
            img_hash,
            parse_scene_json(raw),
            bypass_cache,
            narrative_context=narrative_context,
        )

    def analyze_image_stream(
        self,
        image,
        on_partial=None,
        *,
        bypass_cache: bool = False,
        narrative_context=None,
    ) -> SceneAnalysis:
        img_bytes, mime_type, img_hash, cached = self._prepare_vision_cache(
            image, bypass_cache, narrative_context=narrative_context
        )
        if cached is not None:
            return cached
        if "_chat" in self.__dict__ or on_partial is None:
            return self.analyze_image(
                image, bypass_cache=bypass_cache, narrative_context=narrative_context
            )

        b64 = base64.b64encode(img_bytes).decode("ascii")
        prompt = _inject_narrative_context(ONE_SHOT_VISION_PROMPT, narrative_context)
        payload = {
            "model": self._model,
            "temperature": 0.2,
            "stream": True,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_INSTRUCTION},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{b64}"},
                        },
                    ],
                },
            ],
        }
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": "screen-translater/2.0",
        }
        chunks: list[str] = []
        last_sent, last_trans, last_done = "", "", False
        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
            )
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        obj = json.loads(data_str)
                        delta = (obj.get("choices") or [{}])[0].get("delta", {}).get("content") or ""
                    except Exception:
                        delta = ""
                    if delta:
                        chunks.append(delta)
                        sent, trans, sent_done = extract_partial_scene_state("".join(chunks))
                        trans = strip_english_glosses(trans) if trans else ""
                        if (sent or trans or sent_done) and (
                            (sent, trans, sent_done) != (last_sent, last_trans, last_done)
                        ):
                            last_sent, last_trans, last_done = sent, trans, sent_done
                            _emit_partial(on_partial, sent, trans, sent_done)
        except Exception as e:
            if _is_quota_error(e) or _is_auth_error(e):
                raise
            return self.analyze_image(
                image, bypass_cache=bypass_cache, narrative_context=narrative_context
            )

        raw = "".join(chunks).strip()
        if not raw:
            return self.analyze_image(
                image, bypass_cache=bypass_cache, narrative_context=narrative_context
            )
        return self._finalize_vision_scene(
            img_hash,
            parse_scene_json(raw),
            bypass_cache,
            narrative_context=narrative_context,
        )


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
    ):
        self._state = shared_state if shared_state is not None else _SharedKeyState()
        self._lock = self._state.lock
        self._free = free
        self._paid = paid
        self._cooldown_sec = max(0.0, float(cooldown_sec))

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

    def run(self, fn):
        with self._lock:
            use_paid = (self._paid is not None) and (
                self._state.free_permanently_dead
                or (time.monotonic() < self._state.free_blocked_until)
            )
        if use_paid:
            return fn(self._paid)

        try:
            return fn(self._free)
        except Exception as e:
            if self._paid is None:
                raise
            with self._lock:
                if _is_auth_error(e):
                    self._state.free_permanently_dead = True
                    print(f"무료키 인증 오류({e}) → 유료키로 영구 전환", file=sys.stderr)
                else:
                    reason = "할당량 제한(429)" if _is_quota_error(e) else f"에러: {e}"
                    self._state.free_blocked_until = time.monotonic() + self._cooldown_sec
                    print(
                        f"무료키 실패({reason}) → {int(self._cooldown_sec)}초간 유료키로 전환",
                        file=sys.stderr,
                    )
            return fn(self._paid)


class GeminiFallbackExplainer(Explainer):
    """무료→유료 키 쿨다운 폴백을 적용한 설명기/분석기."""

    def __init__(
        self,
        free: Explainer,
        paid: Explainer,
        cooldown_sec: float = FREE_KEY_COOLDOWN_SEC,
        shared_state: _SharedKeyState | None = None,
    ):
        self._fb = GeminiKeyFallback(
            free, paid, cooldown_sec=cooldown_sec, shared_state=shared_state
        )

    def explain(self, word: str, sentence: str) -> str:
        return self._fb.run(lambda b: b.explain(word, sentence))

    def explain_detail(self, word: str, sentence: str) -> str:
        return self._fb.run(lambda b: b.explain_detail(word, sentence))

    def translate(self, sentence: str, *, narrative_context=None) -> str:
        if narrative_context is not None:
            return self._fb.run(lambda b: b.translate(sentence, narrative_context=narrative_context))
        return self._fb.run(lambda b: b.translate(sentence))

    def analyze_image(
        self, image, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        kwargs: dict = {}
        if bypass_cache:
            kwargs["bypass_cache"] = True
        if narrative_context is not None:
            kwargs["narrative_context"] = narrative_context
        return self._fb.run(lambda b: b.analyze_image(image, **kwargs))

    def analyze_image_stream(
        self,
        image,
        on_partial=None,
        *,
        bypass_cache: bool = False,
        narrative_context=None,
    ) -> SceneAnalysis:
        kwargs: dict = {"on_partial": on_partial}
        if bypass_cache:
            kwargs["bypass_cache"] = True
        if narrative_context is not None:
            kwargs["narrative_context"] = narrative_context
        return self._fb.run(lambda b: b.analyze_image_stream(image, **kwargs))

    def analyze_text(
        self, sentence: str, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        kwargs: dict = {}
        if bypass_cache:
            kwargs["bypass_cache"] = True
        if narrative_context is not None:
            kwargs["narrative_context"] = narrative_context
        return self._fb.run(lambda b: b.analyze_text(sentence, **kwargs))

    def prefetch_explanations(self, sentence: str, words: list[Morpheme]) -> dict[str, str]:
        return self._fb.run(lambda b: b.prefetch_explanations(sentence, words))

    def refine_words_batch(self, items: list[tuple[str, str]]) -> dict[str, RefinedEntry]:
        return self._fb.run(lambda b: b.refine_words_batch(items))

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

    def enable_persistent_cache(self, db_path: Path | str):
        cache = None
        for sub in (self._fb._free, self._fb._paid):
            fn = getattr(sub, "enable_persistent_cache", None)
            if callable(fn):
                c = fn(db_path)
                if cache is None:
                    cache = c
        return cache


# =====================================================================
# 품질 게이트 (Phase 2 COMETKiwi 플러그인 대비 추상 인터페이스 + 휴리스틱)
# =====================================================================


@dataclass
class QualityCheckResult:
    """번역 품질 검사 결과. passed=False면 상위 클라우드 LLM으로 에스컬레이션."""

    passed: bool
    reasons: list[str] = field(default_factory=list)
    score: float | None = None


class TranslationQualityGate(ABC):
    """번역 품질 평가 인터페이스 (추후 COMETKiwi QE 모델 플러그인 가능)."""

    @abstractmethod
    def evaluate(
        self,
        source: str,
        translation: str,
        *,
        proper_nouns: list[str] | None = None,
    ) -> QualityCheckResult: ...


_JP_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_PUNCT_STRIP_RE = re.compile(r"[\s。、！？…―─「」『』（）()\[\]【】,.!?~〜\-]+")


class HeuristicQualityGate(TranslationQualityGate):
    """1차 경량 휴리스틱 게이트 (0ms CPU).

    에스컬레이션 조건:
    - 빈 번역문
    - 반복 루프 검출 (`sanitize_repetition_loop` 변경 발생)
    - 일본어 가나 잔류 비율 초과 (기본 0.25)
    - 문맥 의존 단문 (구두점 제거 후 3음절/3자 이하)
    - 지정된 고유명사 누락
    """

    def __init__(
        self,
        *,
        max_kana_ratio: float = 0.25,
        short_source_len: int = 3,
    ):
        self.max_kana_ratio = max(0.0, float(max_kana_ratio))
        self.short_source_len = max(0, int(short_source_len))

    def evaluate(
        self,
        source: str,
        translation: str,
        *,
        proper_nouns: list[str] | None = None,
    ) -> QualityCheckResult:
        reasons: list[str] = []
        src = (source or "").strip()
        tr = (translation or "").strip()

        if not tr:
            reasons.append("empty_translation")
            return QualityCheckResult(passed=False, reasons=reasons, score=0.0)

        if sanitize_repetition_loop(tr) != tr:
            reasons.append("repetition_loop")

        compact_tr = _PUNCT_STRIP_RE.sub("", tr)
        if compact_tr:
            kana_cnt = len(_JP_KANA_RE.findall(compact_tr))
            kana_ratio = kana_cnt / float(len(compact_tr))
            if kana_ratio > self.max_kana_ratio:
                reasons.append(f"japanese_residual:{kana_ratio:.2f}")

        compact_src = _PUNCT_STRIP_RE.sub("", src)
        if 0 < len(compact_src) <= self.short_source_len:
            reasons.append(f"short_context_dependent:{len(compact_src)}")

        if proper_nouns:
            for noun in proper_nouns:
                if isinstance(noun, tuple) and len(noun) == 2:
                    src_term = (noun[0] or "").strip()
                    tgt_term = (noun[1] or "").strip()
                    if src_term and tgt_term and src_term in src and tgt_term not in tr:
                        reasons.append(f"missing_proper_noun:{src_term}->{tgt_term}")
                else:
                    clean = (str(noun) if noun is not None else "").strip()
                    if clean and clean in src and clean not in tr:
                        reasons.append(f"missing_proper_noun:{clean}")

        passed = not reasons
        score = 1.0 if passed else max(0.0, 1.0 - 0.3 * len(reasons))
        return QualityCheckResult(passed=passed, reasons=reasons, score=score)


# =====================================================================
# 로컬 경량 번역 백엔드 (PLaMo 3 Translate 2B / Index-Translate 격리 슬롯)
# =====================================================================


def _extract_narrative_parts(narrative_context) -> tuple[list[dict], dict[str, str]]:
    if narrative_context is None:
        return [], {}
    if isinstance(narrative_context, dict):
        turns = list(narrative_context.get("recent_turns") or [])
        gloss = dict(narrative_context.get("glossary") or {})
        return turns, gloss
    turns = list(getattr(narrative_context, "recent_turns", None) or [])
    gloss = dict(getattr(narrative_context, "glossary", None) or {})
    return turns, gloss


class PLaMoLocalExplainer(_CachedTextExplainer):
    """PLaMo 3 Translate 2B (~1.8GB GGUF) OpenAI 호환 `llama.cpp` 어댑터.

    Galaxy Book 4 Pro 16인치 (Meteor Lake Intel Arc iGPU) 권장 실행 플래그:
        llama-server -m plamo-3-translate-2b-Q4_K_M.gguf --ngl 99 -c 2048 --port 8080
    (Vulkan iGPU 오프로드는 긴 프롬프트 TTFT 기준 CPU 대비 ~5.5배 빠르며 컨텍스트를 2048로 절제해 공유 RAM을 보호한다.)
    """

    prefer_ocr_before_translate: bool = True

    def __init__(
        self,
        base_url: str = LOCAL_LLM_BASE_URL,
        model: str = LOCAL_TRANSLATE_MODEL,
        tone_mode: str = LOCAL_TONE_MODE,
        timeout_sec: float = LOCAL_TRANSLATE_TIMEOUT_SEC,
        api_key: str = "local",
        general_explainer: Explainer | None = None,
    ):
        super().__init__()
        self._base_url = (base_url or LOCAL_LLM_BASE_URL).strip().rstrip("/")
        self._model = (model or LOCAL_TRANSLATE_MODEL).strip()
        self._tone_mode = (tone_mode or LOCAL_TONE_MODE).strip().lower()
        if self._tone_mode not in ("auto", "plain", "polite"):
            self._tone_mode = "auto"
        self._timeout = max(1.0, float(timeout_sec))
        self._api_key = (api_key or "local").strip()
        self._general_explainer = general_explainer

    def _call_text_llm(self, prompt: str, json_mode: bool = False) -> str:
        payload = {
            "model": self._model,
            "temperature": 0.1,
            "messages": [{"role": "user", "content": prompt}],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        return post_openai_chat(self._base_url, self._api_key, payload, self._timeout)

    def build_plamo_payload(
        self,
        sentence: str,
        *,
        narrative_context=None,
        tone_mode: str | None = None,
    ) -> dict:
        """PLaMo 3 Translate 네이티브 문맥(surrounding context)·용어집(glossary)·어투(plain/polite) 포맷 구성."""
        tone = (tone_mode or self._tone_mode).strip().lower()
        if tone not in ("auto", "plain", "polite"):
            tone = "auto"

        turns, glossary = _extract_narrative_parts(narrative_context)
        surrounding_lines: list[str] = []
        for t in turns:
            src = str(t.get("source_text") or "").strip()
            tr = str(t.get("translated_text") or "").strip()
            spk = str(t.get("speaker_id") or "").strip()
            if src:
                head = f"{spk}: " if spk else ""
                surrounding_lines.append(f"{head}{src} -> {tr}" if tr else f"{head}{src}")

        sections = [
            f"<|plamo:op|>dataset\ntranslation\n<|plamo:op|>input lang=Japanese",
        ]
        if tone in ("plain", "polite"):
            sections.append(f"tone={tone}")
        if glossary:
            glossary_lines = [f"{k} => {v}" for k, v in glossary.items() if k and v]
            if glossary_lines:
                sections.append("glossary:\n" + "\n".join(glossary_lines))
        if surrounding_lines:
            sections.append("context:\n" + "\n".join(surrounding_lines))
        sections.append(sentence.strip())
        prompt_text = "\n".join(sections) + "\n<|plamo:op|>output lang=Korean\n"

        metadata: dict = {
            "source_lang": "Japanese",
            "target_lang": "Korean",
            "tone": tone,
        }
        if surrounding_lines:
            metadata["context"] = surrounding_lines
        if glossary:
            metadata["glossary"] = glossary

        return {
            "model": self._model,
            "temperature": 0.1,
            "messages": [{"role": "user", "content": prompt_text}],
            "plamo_metadata": metadata,
        }

    def _post_plamo(self, payload: dict) -> str:
        # OpenAI 호환 서버(llama.cpp)에 표준 필드만 전달
        wire_payload = {
            k: v for k, v in payload.items() if k != "plamo_metadata"
        }
        return post_openai_chat(self._base_url, self._api_key, wire_payload, self._timeout)

    def translate(
        self, sentence: str, *, narrative_context=None, bypass_cache: bool = False
    ) -> str:
        clean = (sentence or "").strip()
        if not clean:
            return ""
        ns = f"plamo:{self._model}:{self._tone_mode}"
        cache_key = _build_translate_cache_key(clean, narrative_context, namespace=ns)
        if not bypass_cache:
            cached = self._get_cached_text(cache_key)
            if cached:
                return cached
        payload = self.build_plamo_payload(clean, narrative_context=narrative_context)
        raw = self._post_plamo(payload)
        res = sanitize_repetition_loop(strip_english_glosses(raw))
        self._put_cached_text(cache_key, res)
        return res

    def analyze_text(
        self, sentence: str, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        clean = (sentence or "").strip()
        if not clean:
            return SceneAnalysis()
        cache_key = _build_scene_cache_key(clean, narrative_context)
        if not bypass_cache:
            cached = self._text_cache.get(cache_key)
            if isinstance(cached, SceneAnalysis):
                return cached
        tr = self.translate(
            clean, narrative_context=narrative_context, bypass_cache=bypass_cache
        )
        scene = SceneAnalysis(sentence=clean, translation=tr, morphs=[])
        if tr:
            self._text_cache.put(cache_key, scene)
        return scene

    def explain(self, word: str, sentence: str) -> str:
        if self._general_explainer is not None:
            return self._general_explainer.explain(word, sentence)
        return ""

    def explain_detail(self, word: str, sentence: str) -> str:
        if self._general_explainer is not None:
            return self._general_explainer.explain_detail(word, sentence)
        return ""

    def prefetch_explanations(self, sentence: str, words: list[Morpheme]) -> dict[str, str]:
        if self._general_explainer is not None:
            return self._general_explainer.prefetch_explanations(sentence, words)
        return {}

    def get_cached_explanation(self, word: str, sentence: str) -> str | None:
        if self._general_explainer is not None:
            return self._general_explainer.get_cached_explanation(word, sentence)
        return None

    def get_cached_detail_explanation(self, word: str, sentence: str) -> str | None:
        if self._general_explainer is not None:
            return self._general_explainer.get_cached_detail_explanation(word, sentence)
        return None

    def refine_words_batch(self, items: list[tuple[str, str]]) -> dict[str, RefinedEntry]:
        if self._general_explainer is not None:
            return self._general_explainer.refine_words_batch(items)
        return {}


class IndexTranslateLocalExplainer(_CachedTextExplainer):
    """Index-Translate 옵션 슬롯 (32GB+ RAM 권장, 기본 비활성).

    엄격한 역할 격리: 번역 전용 모델이므로 explain_detail / refine_words_batch 는
    절대 Index-Translate 엔드포인트로 전송하지 않고 general_explainer 로만 라우팅한다.
    """

    prefer_ocr_before_translate: bool = True

    def __init__(
        self,
        base_url: str = LOCAL_LLM_BASE_URL,
        model: str = "index-translate-9b",
        timeout_sec: float = LOCAL_TRANSLATE_TIMEOUT_SEC,
        api_key: str = "local",
        general_explainer: Explainer | None = None,
    ):
        super().__init__()
        self._base_url = (base_url or LOCAL_LLM_BASE_URL).strip().rstrip("/")
        self._model = (model or "index-translate-9b").strip()
        self._timeout = max(1.0, float(timeout_sec))
        self._api_key = (api_key or "local").strip()
        self._general_explainer = general_explainer

    def _call_text_llm(self, prompt: str, json_mode: bool = False) -> str:
        payload = {
            "model": self._model,
            "temperature": 0.1,
            "messages": [{"role": "user", "content": prompt}],
        }
        return post_openai_chat(self._base_url, self._api_key, payload, self._timeout)

    def translate(
        self, sentence: str, *, narrative_context=None, bypass_cache: bool = False
    ) -> str:
        clean = (sentence or "").strip()
        if not clean:
            return ""
        ns = f"index:{self._model}"
        cache_key = _build_translate_cache_key(clean, narrative_context, namespace=ns)
        if not bypass_cache:
            cached = self._get_cached_text(cache_key)
            if cached:
                return cached
        prompt = _inject_narrative_context(
            TRANSLATE_PROMPT.format(sentence=clean), narrative_context
        )
        res = sanitize_repetition_loop(strip_english_glosses(self._call_text_llm(prompt)))
        self._put_cached_text(cache_key, res)
        return res

    def analyze_text(
        self, sentence: str, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        clean = (sentence or "").strip()
        if not clean:
            return SceneAnalysis()
        tr = self.translate(
            clean, narrative_context=narrative_context, bypass_cache=bypass_cache
        )
        return SceneAnalysis(sentence=clean, translation=tr, morphs=[])

    def explain(self, word: str, sentence: str) -> str:
        if self._general_explainer is not None:
            return self._general_explainer.explain(word, sentence)
        return ""

    def explain_detail(self, word: str, sentence: str) -> str:
        # 번역 전용 모델 호출 금지 — 범용 LLM 경로로 강제 격리
        if self._general_explainer is not None:
            return self._general_explainer.explain_detail(word, sentence)
        return ""

    def prefetch_explanations(self, sentence: str, words: list[Morpheme]) -> dict[str, str]:
        if self._general_explainer is not None:
            return self._general_explainer.prefetch_explanations(sentence, words)
        return {}

    def get_cached_explanation(self, word: str, sentence: str) -> str | None:
        if self._general_explainer is not None:
            return self._general_explainer.get_cached_explanation(word, sentence)
        return None

    def get_cached_detail_explanation(self, word: str, sentence: str) -> str | None:
        if self._general_explainer is not None:
            return self._general_explainer.get_cached_detail_explanation(word, sentence)
        return None

    def refine_words_batch(self, items: list[tuple[str, str]]) -> dict[str, RefinedEntry]:
        # 번역 전용 모델 호출 금지 — 범용 LLM 경로로 강제 격리
        if self._general_explainer is not None:
            return self._general_explainer.refine_words_batch(items)
        return {}


class HybridTranslationExplainer(Explainer):
    """로컬 번역기 + 품질 게이트 + 클라우드 범용 LLM 에스컬레이션 하이브리드 백엔드."""

    prefer_ocr_before_translate: bool = True

    def __init__(
        self,
        local_translator: Explainer,
        cloud_explainer: Explainer | None = None,
        quality_gate: TranslationQualityGate | None = None,
    ):
        self._local = local_translator
        self._cloud = cloud_explainer
        self._gate = quality_gate if quality_gate is not None else HeuristicQualityGate()
        self._status_lock = threading.Lock()
        self.last_escalated: bool = False
        self.last_escalation_reasons: list[str] = []

    def _set_escalation_status(self, escalated: bool, reasons: list[str]) -> None:
        with self._status_lock:
            self.last_escalated = escalated
            self.last_escalation_reasons = list(reasons)

    def _proper_nouns_from_context(self, narrative_context) -> list[tuple[str, str]]:
        if narrative_context is None:
            return []
        glossary = (
            narrative_context.get("glossary")
            if isinstance(narrative_context, dict)
            else getattr(narrative_context, "glossary", None)
        ) or {}
        pairs: list[tuple[str, str]] = []
        if isinstance(glossary, dict):
            for src_term, tgt_term in glossary.items():
                s = str(src_term or "").strip()
                t = str(tgt_term or "").strip()
                if s and t and "→" not in s and "(" not in s:
                    pair = (s, t)
                    if pair not in pairs:
                        pairs.append(pair)
        return pairs

    def _call_translate(
        self, expl: Explainer, sentence: str, *, narrative_context=None, bypass_cache: bool = False
    ) -> str:
        if bypass_cache:
            try:
                return expl.translate(
                    sentence, narrative_context=narrative_context, bypass_cache=True
                )
            except TypeError as exc:
                if "bypass_cache" not in str(exc):
                    raise
        return expl.translate(sentence, narrative_context=narrative_context)

    def translate(
        self, sentence: str, *, narrative_context=None, bypass_cache: bool = False
    ) -> str:
        self._set_escalation_status(False, [])
        local_tr = ""
        try:
            local_tr = self._call_translate(
                self._local,
                sentence,
                narrative_context=narrative_context,
                bypass_cache=bypass_cache,
            )
        except Exception as e:  # noqa: BLE001
            reasons = [f"local_error:{type(e).__name__}"]
            if self._cloud is not None:
                self._set_escalation_status(True, reasons)
                return self._call_translate(
                    self._cloud,
                    sentence,
                    narrative_context=narrative_context,
                    bypass_cache=bypass_cache,
                )
            self._set_escalation_status(False, reasons)
            return ""

        check = self._gate.evaluate(
            sentence,
            local_tr,
            proper_nouns=self._proper_nouns_from_context(narrative_context),
        )
        if not check.passed and self._cloud is not None:
            self._set_escalation_status(True, list(check.reasons))
            return self._call_translate(
                self._cloud,
                sentence,
                narrative_context=narrative_context,
                bypass_cache=bypass_cache,
            )
        return local_tr

    def analyze_text(
        self, sentence: str, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        tr = self.translate(
            sentence, narrative_context=narrative_context, bypass_cache=bypass_cache
        )
        return SceneAnalysis(sentence=(sentence or "").strip(), translation=tr, morphs=[])

    def analyze_image(
        self, image, *, bypass_cache: bool = False, narrative_context=None
    ) -> SceneAnalysis:
        if self._cloud is not None:
            return self._cloud.analyze_image(
                image, bypass_cache=bypass_cache, narrative_context=narrative_context
            )
        raise NotImplementedError("하이브리드 로컬 전용 모드에서는 비전 원샷 분석 미지원")

    def analyze_image_stream(
        self,
        image,
        on_partial=None,
        *,
        bypass_cache: bool = False,
        narrative_context=None,
    ) -> SceneAnalysis:
        if self._cloud is not None:
            return self._cloud.analyze_image_stream(
                image,
                on_partial=on_partial,
                bypass_cache=bypass_cache,
                narrative_context=narrative_context,
            )
        raise NotImplementedError("하이브리드 로컬 전용 모드에서는 비전 스트림 분석 미지원")

    def explain(self, word: str, sentence: str) -> str:
        if self._cloud is not None:
            return self._cloud.explain(word, sentence)
        return self._local.explain(word, sentence)

    def explain_detail(self, word: str, sentence: str) -> str:
        if self._cloud is not None:
            return self._cloud.explain_detail(word, sentence)
        return self._local.explain_detail(word, sentence)

    def prefetch_explanations(self, sentence: str, words: list[Morpheme]) -> dict[str, str]:
        if self._cloud is not None:
            return self._cloud.prefetch_explanations(sentence, words)
        return {}

    def refine_words_batch(self, items: list[tuple[str, str]]) -> dict[str, RefinedEntry]:
        if self._cloud is not None:
            return self._cloud.refine_words_batch(items)
        return self._local.refine_words_batch(items)

    def get_cached_explanation(self, word: str, sentence: str) -> str | None:
        if self._cloud is not None:
            return self._cloud.get_cached_explanation(word, sentence)
        return None

    def get_cached_detail_explanation(self, word: str, sentence: str) -> str | None:
        if self._cloud is not None:
            return self._cloud.get_cached_detail_explanation(word, sentence)
        return None

    def enable_persistent_cache(self, db_path: Path | str):
        # Hybrid 모드에서는 검증 전 로컬 번역이 공유 캐시에 저장되지 않도록 클라우드에만 연결한다.
        if self._cloud is not None:
            fn = getattr(self._cloud, "enable_persistent_cache", None)
            if callable(fn):
                return fn(db_path)
        fn = getattr(self._local, "enable_persistent_cache", None)
        if callable(fn):
            return fn(db_path)
        return None


def _is_quota_error(e: Exception) -> bool:
    code = getattr(e, "code", None)
    msg = str(e).upper()
    return code == 429 or "429" in msg or "RESOURCE_EXHAUSTED" in msg or "RATE_LIMIT" in msg


def _is_auth_error(e: Exception) -> bool:
    code = getattr(e, "code", None)
    msg = str(e).upper()
    return code in (401, 403) or "API_KEY_INVALID" in msg or "PERMISSION_DENIED" in msg


def build_explainer() -> Explainer | None:
    """환경변수의 키 및 TRANSLATION_PROVIDER 설정으로 Explainer 구성."""

    def _attach_cache(expl):
        if expl is not None:
            try:
                expl.enable_persistent_cache(APP_DIR / "llm_cache.db")
            except Exception:  # noqa: BLE001, S110
                pass
        return expl

    def _make_gemini(key: str | None) -> GeminiExplainer | None:
        if not key or not key.strip():
            return None
        try:
            return _attach_cache(GeminiExplainer(key.strip()))
        except Exception as e:
            print(f"Gemini 초기화 실패: {e}", file=sys.stderr)
            return None

    def _make_openai(key: str | None) -> OpenAICompatExplainer | None:
        if not key or not key.strip():
            return None
        try:
            return _attach_cache(OpenAICompatExplainer(key.strip()))
        except Exception as e:
            print(f"OpenAI 호환 백엔드 초기화 실패: {e}", file=sys.stderr)
            return None

    backend_pref = os.environ.get("LLM_BACKEND", LLM_BACKEND).strip().lower()
    provider = os.environ.get("TRANSLATION_PROVIDER", TRANSLATION_PROVIDER).strip().lower()
    local_base = os.environ.get("LOCAL_LLM_BASE_URL", LOCAL_LLM_BASE_URL).strip()
    local_model = os.environ.get("LOCAL_TRANSLATE_MODEL", LOCAL_TRANSLATE_MODEL).strip()
    local_tone = os.environ.get("LOCAL_TONE_MODE", LOCAL_TONE_MODE).strip().lower()
    gate_enabled = os.environ.get("QUALITY_GATE_ENABLED", str(QUALITY_GATE_ENABLED)).strip().lower() not in (
        "0", "false", "no", "off",
    )

    gemini_free = _make_gemini(os.environ.get("GEMINI_API_KEY"))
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
        cloud_exp: Explainer | None = openai_exp or gemini_exp
    elif backend_pref == "gemini":
        cloud_exp = gemini_exp or openai_exp
    elif gemini_exp and openai_exp:
        cloud_exp = GeminiFallbackExplainer(gemini_exp, openai_exp)
    else:
        cloud_exp = gemini_exp or openai_exp

    if provider == "local_plamo":
        return _attach_cache(
            PLaMoLocalExplainer(
                base_url=local_base,
                model=local_model,
                tone_mode=local_tone,
                general_explainer=cloud_exp,
            )
        )
    if provider == "local_index":
        index_model = os.environ.get("LOCAL_TRANSLATE_MODEL", "").strip() or "index-translate-9b"
        return _attach_cache(
            IndexTranslateLocalExplainer(
                base_url=local_base,
                model=index_model,
                general_explainer=cloud_exp,
            )
        )
    if provider == "hybrid":
        local_exp = PLaMoLocalExplainer(
            base_url=local_base,
            model=local_model,
            tone_mode=local_tone,
            general_explainer=cloud_exp,
        )
        if cloud_exp is None:
            return _attach_cache(local_exp)
        gate = HeuristicQualityGate() if gate_enabled else _AlwaysPassGate()
        return HybridTranslationExplainer(local_exp, cloud_exp, quality_gate=gate)

    return cloud_exp


class _AlwaysPassGate(TranslationQualityGate):
    def evaluate(
        self,
        source: str,
        translation: str,
        *,
        proper_nouns: list[str] | None = None,
    ) -> QualityCheckResult:
        return QualityCheckResult(passed=bool((translation or "").strip()), score=1.0)
