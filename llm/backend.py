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
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass, field

from config import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_OPENAI_MODEL,
    FREE_KEY_COOLDOWN_SEC,
    GEMINI_TIMEOUT_MS,
    LLM_BACKEND,
    VISION_MAX_DIM,
    VISION_WEBP_QUALITY,
)
from morph.tokenizer import Morpheme, is_punct_token, to_hiragana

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

BATCH_EXPLAIN_PROMPT = (
    "다음 일본어 문장에 등장하는 단어들의 문맥상 의미를 한국어로 간결하게 1줄씩 설명해줘.\n"
    "규칙:\n"
    "- 한자어면 한국 한자음과 뜻 포함.\n"
    "- 강조 표시(*, **) 쓰지 말 것.\n"
    "- 각 단어(표제어)를 키로 하고 1줄 설명을 값으로 하는 JSON 객체로 반환해.\n"
    '출력 JSON 형식: {{"단어1": "설명1", "단어2": "설명2"}}\n'
    "문장: {sentence}\n"
    "단어 목록: {words}"
)

ONE_SHOT_VISION_PROMPT = (
    "이미지에 보이는 일본어 텍스트를 전사하고 한국어로 번역한 뒤, 핵심 단어를 추출해 JSON으로 답해줘.\n"
    "규칙:\n"
    "1. sentence: 이미지의 일본어 원문 그대로 전사 (한 문장이 여러 줄로 접혀 있으면 한 줄로 잇고, 서로 다른 대사·말풍선만 \\n 구분. 후리가나는 제외).\n"
    "2. translation: 문맥에 맞는 자연스러운 한국어 번역 (강조 기호 없이).\n"
    "3. words: 학습 가치가 있는 주요 어절/단어 배열.\n"
    "   - 필수 제외: 1글자 단순 조사(の, が, は, を, に, で, と 등) 및 단순 구두점은 절대 포함하지 말 것.\n"
    "   - 동사·형용사 활용형은 어미까지 한 덩어리로 묶음 (예: 食べちゃった -> s:'食べちゃった', l:'食べる', r:'たべちゃった', p:'動詞').\n"
    "   - s: 문장 내 표면형, l: 사전 기본형, r: 히라가나 읽기, p: 품사\n"
    "일본어 텍스트가 없으면 sentence, translation은 빈 문자열, words는 빈 배열로 반환.\n"
    '출력 JSON 형식: {"sentence":"...","translation":"...","words":[{"s":"...","l":"...","r":"...","p":"..."}]}'
)

ONE_SHOT_TEXT_PROMPT = (
    "다음 일본어 문장을 자연스러운 한국어로 번역하고, 핵심 단어를 추출해 JSON으로 답해줘.\n"
    "규칙:\n"
    "1. translation: 문맥에 맞는 자연스러운 한국어 번역 (강조 기호 없이).\n"
    "2. words: 학습 가치가 있는 주요 어절/단어 배열 (1글자 단순 조사 및 구두점 제외, 동사·형용사 활용형은 한 덩어리).\n"
    "   - s: 표면형, l: 사전 기본형, r: 히라가나 읽기, p: 품사\n"
    '출력 JSON 형식: {"sentence":"...","translation":"...","words":[{"s":"...","l":"...","r":"...","p":"..."}]}\n'
    "문장: {sentence}"
)

VOCAB_REFINE_PROMPT = (
    "다음 일본어 단어 목록에 대해 각 단어의 JLPT 등급(N1~N5 또는 기타)과 문맥을 반영한 정제된 사전식 의미를 JSON으로 답해줘.\n"
    "규칙:\n"
    "1. jlpt: N1, N2, N3, N4, N5 중 하나 (해당 없거나 불명확하면 기타).\n"
    "2. meaning: 단어의 핵심 의미/한국어 표제어 뜻 (간결하게 1~2개).\n"
    "3. nuance: 주어진 문맥에서의 뉘앙스나 용법 (1줄, 없으면 빈 문자열).\n"
    "4. kanji: 한자어인 경우 각 한자의 한국 한자음과 뜻 (예: 裏(속 리) · 切(끊을 절), 없으면 빈 문자열).\n"
    "5. 강조 표시(*, **) 쓰지 말 것.\n"
    '출력 JSON 형식: {{"단어": {{"jlpt": "N1", "meaning": "...", "nuance": "...", "kanji": "..."}}}}\n'
    "단어 및 문맥 목록:\n{items}"
)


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


def encode_image_for_vision(
    image,
    max_dim: int = VISION_MAX_DIM,
    webp_quality: int = VISION_WEBP_QUALITY,
) -> tuple[bytes, str]:
    """이미지를 비전 API 전송용으로 최적화(긴 변 제한 + WebP 인코딩, 실패 시 PNG)."""
    from PIL import Image as PILImage

    if isinstance(image, str):
        image = PILImage.open(image)
    img = image.convert("RGB")
    w, h = img.size
    if w <= 0 or h <= 0:
        return b"", "image/png"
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
            return SceneAnalysis(sentence=fallback_sentence, translation=cleaned, morphs=[])
        return SceneAnalysis(sentence=cleaned, translation="", morphs=[])

    raw_sentence = str(data.get("sentence") or fallback_sentence or "").replace("\\n", "\n").strip()
    lines = [ln.strip() for ln in raw_sentence.splitlines() if ln.strip()]
    sentence = "\n".join(lines)
    translation = str(data.get("translation") or "").replace("\\n", "\n").strip()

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
            meaning = str(item.get("m") or item.get("meaning") or item.get("explanation") or "").strip()
            punct = is_punct_token(surface, pos)
            morphs.append(
                Morpheme(
                    surface=surface,
                    lemma=lemma,
                    reading=reading,
                    pos=pos,
                    meaning=meaning,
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
            meaning = str(val.get("meaning") or "").strip()
            nuance = str(val.get("nuance") or "").strip()
            kanji = str(val.get("kanji") or "").strip()
            result[word] = RefinedEntry(
                jlpt=jlpt,
                meaning=meaning,
                nuance=nuance,
                kanji=kanji,
            )
        elif isinstance(val, str):
            meaning = val.strip()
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


class Explainer(ABC):
    @abstractmethod
    def explain(self, word: str, sentence: str) -> str: ...

    @abstractmethod
    def translate(self, sentence: str) -> str: ...

    def analyze_image(self, image) -> SceneAnalysis:
        """캡처 이미지 → 원문 + 한국어 번역 + 단어 분석 (원샷). 미지원 백엔드는 NotImplementedError."""
        raise NotImplementedError

    def analyze_text(self, sentence: str) -> SceneAnalysis:
        """일본어 문장 텍스트 → 한국어 번역 + 단어 분석 (원샷)."""
        raise NotImplementedError

    def prefetch_explanations(self, sentence: str, words: list[Morpheme]) -> dict[str, str]:
        """문장 내 핵심 단어들의 문맥 설명을 백그라운드 1회 배치 호출로 미리 캐시에 적재."""
        return {}

    def get_cached_explanation(self, word: str, sentence: str) -> str | None:
        """캐시에 이미 적재된 한국어 설명이 있으면 동기 반환, 없으면 None."""
        return None

    def refine_words_batch(self, items: list[tuple[str, str]]) -> dict[str, RefinedEntry]:
        """단어 목록(단어, 문맥 문장)의 JLPT 등급 및 사전식 의미를 배치 정제."""
        return {}


class GeminiExplainer(Explainer):
    def __init__(
        self,
        api_key: str,
        model: str | None = None,
        vision_model: str | None = None,
        timeout_ms: int = GEMINI_TIMEOUT_MS,
    ):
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
        self._text_cache = _LRUCache(256)
        self._image_cache = _LRUCache(64)

    def _gen(self, contents, model: str | None = None, json_mode: bool = False) -> str:
        from google.genai import types

        target_model = model or self._model
        if json_mode:
            try:
                cfg = types.GenerateContentConfig(response_mime_type="application/json")
                r = self._client.models.generate_content(
                    model=target_model, contents=contents, config=cfg
                )
                return (r.text or "").strip()
            except Exception as e:
                if _is_quota_error(e) or _is_auth_error(e):
                    raise
        r = self._client.models.generate_content(model=target_model, contents=contents)
        return (r.text or "").strip()

    def explain(self, word: str, sentence: str) -> str:
        cache_key = f"exp:{word}|{sentence}"
        cached = self._text_cache.get(cache_key)
        if isinstance(cached, str) and cached:
            return cached
        res = self._gen(PROMPT.format(word=word, sentence=sentence))
        if res:
            self._text_cache.put(cache_key, res)
        return res

    def translate(self, sentence: str) -> str:
        cache_key = f"tr:{sentence}"
        cached = self._text_cache.get(cache_key)
        if isinstance(cached, str) and cached:
            return cached
        res = self._gen(TRANSLATE_PROMPT.format(sentence=sentence))
        if res:
            self._text_cache.put(cache_key, res)
        return res

    def get_cached_explanation(self, word: str, sentence: str) -> str | None:
        cached = self._text_cache.get(f"exp:{word}|{sentence}")
        return cached if isinstance(cached, str) else None

    def prefetch_explanations(self, sentence: str, words: list[Morpheme]) -> dict[str, str]:
        sentence = (sentence or "").strip()
        if not sentence or not words:
            return {}
        targets = []
        for w in words:
            if _is_skip_prefetch_word(w):
                continue
            lemma = getattr(w, "lemma", "") or getattr(w, "surface", "")
            if lemma and not self._text_cache.get(f"exp:{lemma}|{sentence}"):
                targets.append(lemma)
        if not targets:
            return {}
        unique_targets = list(dict.fromkeys(targets))
        prompt = BATCH_EXPLAIN_PROMPT.format(
            sentence=sentence, words=", ".join(unique_targets)
        )
        try:
            raw = self._gen(prompt, json_mode=True)
            data = _extract_json_dict(raw) or {}
        except Exception:
            return {}
        result = {}
        for w in words:
            if _is_skip_prefetch_word(w):
                continue
            val = data.get(w.lemma) or data.get(w.surface)
            if val and isinstance(val, str):
                cleaned = val.strip()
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
            raw = self._gen(prompt, json_mode=True)
            return parse_refine_json(raw)
        except Exception as e:
            if _is_quota_error(e) or _is_auth_error(e):
                raise
            return {}

    def analyze_image(self, image) -> SceneAnalysis:
        from google.genai import types

        img_bytes, mime_type = encode_image_for_vision(image)
        img_hash = hashlib.md5(img_bytes).hexdigest()
        cached = self._image_cache.get(img_hash)
        if isinstance(cached, SceneAnalysis):
            return cached

        part = types.Part.from_bytes(data=img_bytes, mime_type=mime_type)
        raw = self._gen([part, ONE_SHOT_VISION_PROMPT], model=self._vision_model, json_mode=True)
        scene = parse_scene_json(raw)
        if scene.sentence or scene.translation:
            self._image_cache.put(img_hash, scene)
        self._warm_cache(scene)
        return scene

    def analyze_text(self, sentence: str) -> SceneAnalysis:
        sentence = (sentence or "").strip()
        if not sentence:
            return SceneAnalysis()
        cache_key = f"scene:{sentence}"
        cached = self._text_cache.get(cache_key)
        if isinstance(cached, SceneAnalysis):
            return cached
        raw = self._gen(
            ONE_SHOT_TEXT_PROMPT.format(sentence=sentence),
            model=self._model,
            json_mode=True,
        )
        scene = parse_scene_json(raw, fallback_sentence=sentence)
        if scene.translation or scene.morphs:
            self._text_cache.put(cache_key, scene)
            self._warm_cache(scene)
        return scene

    def _warm_cache(self, scene: SceneAnalysis) -> None:
        if not scene.sentence:
            return
        if scene.translation:
            self._text_cache.put(f"tr:{scene.sentence}", scene.translation)
        for m in scene.morphs:
            if m.meaning:
                self._text_cache.put(f"exp:{m.lemma}|{scene.sentence}", m.meaning)
                self._text_cache.put(f"exp:{m.surface}|{scene.sentence}", m.meaning)


class OpenAICompatExplainer(Explainer):
    """OpenAI 호환 API 백엔드 (gpt-5.4-nano, Groq qwen/qwen3.8-27b, DeepSeek, Ollama 등)."""

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        timeout_sec: float | None = None,
    ):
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
        self._timeout = timeout_sec or (GEMINI_TIMEOUT_MS / 1000.0)
        self._text_cache = _LRUCache(256)
        self._image_cache = _LRUCache(64)

    def _chat(self, messages: list[dict], json_mode: bool = False) -> str:
        url = f"{self._base_url}/chat/completions"
        payload: dict = {
            "model": self._model,
            "messages": messages,
            "temperature": 0.2,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": "screen-translater/2.0",
        }

        def _send(body_dict: dict) -> str:
            data = json.dumps(body_dict).encode("utf-8")
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                resp_obj = json.loads(resp.read().decode("utf-8"))
            choices = resp_obj.get("choices") or []
            if not choices:
                return ""
            msg = choices[0].get("message") or {}
            return (msg.get("content") or "").strip()

        try:
            return _send(payload)
        except urllib.error.HTTPError as e:
            if json_mode and e.code == 400:
                payload.pop("response_format", None)
                return _send(payload)
            raise

    def explain(self, word: str, sentence: str) -> str:
        cache_key = f"exp:{word}|{sentence}"
        cached = self._text_cache.get(cache_key)
        if isinstance(cached, str) and cached:
            return cached
        res = self._chat([{"role": "user", "content": PROMPT.format(word=word, sentence=sentence)}])
        if res:
            self._text_cache.put(cache_key, res)
        return res

    def translate(self, sentence: str) -> str:
        cache_key = f"tr:{sentence}"
        cached = self._text_cache.get(cache_key)
        if isinstance(cached, str) and cached:
            return cached
        res = self._chat([{"role": "user", "content": TRANSLATE_PROMPT.format(sentence=sentence)}])
        if res:
            self._text_cache.put(cache_key, res)
        return res

    def get_cached_explanation(self, word: str, sentence: str) -> str | None:
        cached = self._text_cache.get(f"exp:{word}|{sentence}")
        return cached if isinstance(cached, str) else None

    def prefetch_explanations(self, sentence: str, words: list[Morpheme]) -> dict[str, str]:
        sentence = (sentence or "").strip()
        if not sentence or not words:
            return {}
        targets = []
        for w in words:
            if _is_skip_prefetch_word(w):
                continue
            lemma = getattr(w, "lemma", "") or getattr(w, "surface", "")
            if lemma and not self._text_cache.get(f"exp:{lemma}|{sentence}"):
                targets.append(lemma)
        if not targets:
            return {}
        unique_targets = list(dict.fromkeys(targets))
        prompt = BATCH_EXPLAIN_PROMPT.format(
            sentence=sentence, words=", ".join(unique_targets)
        )
        try:
            raw = self._chat([{"role": "user", "content": prompt}], json_mode=True)
            data = _extract_json_dict(raw) or {}
        except Exception:
            return {}
        result = {}
        for w in words:
            if _is_skip_prefetch_word(w):
                continue
            val = data.get(w.lemma) or data.get(w.surface)
            if val and isinstance(val, str):
                cleaned = val.strip()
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
            raw = self._chat([{"role": "user", "content": prompt}], json_mode=True)
            return parse_refine_json(raw)
        except Exception:
            return {}

    def analyze_image(self, image) -> SceneAnalysis:
        img_bytes, mime_type = encode_image_for_vision(image)
        img_hash = hashlib.md5(img_bytes).hexdigest()
        cached = self._image_cache.get(img_hash)
        if isinstance(cached, SceneAnalysis):
            return cached

        b64 = base64.b64encode(img_bytes).decode("ascii")
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": ONE_SHOT_VISION_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime_type};base64,{b64}"},
                    },
                ],
            }
        ]
        raw = self._chat(messages, json_mode=True)
        scene = parse_scene_json(raw)
        if scene.sentence or scene.translation:
            self._image_cache.put(img_hash, scene)
        self._warm_cache(scene)
        return scene

    def analyze_text(self, sentence: str) -> SceneAnalysis:
        sentence = (sentence or "").strip()
        if not sentence:
            return SceneAnalysis()
        cache_key = f"scene:{sentence}"
        cached = self._text_cache.get(cache_key)
        if isinstance(cached, SceneAnalysis):
            return cached
        raw = self._chat(
            [{"role": "user", "content": ONE_SHOT_TEXT_PROMPT.format(sentence=sentence)}],
            json_mode=True,
        )
        scene = parse_scene_json(raw, fallback_sentence=sentence)
        if scene.translation or scene.morphs:
            self._text_cache.put(cache_key, scene)
            self._warm_cache(scene)
        return scene

    def _warm_cache(self, scene: SceneAnalysis) -> None:
        if not scene.sentence:
            return
        if scene.translation:
            self._text_cache.put(f"tr:{scene.sentence}", scene.translation)
        for m in scene.morphs:
            if m.meaning:
                self._text_cache.put(f"exp:{m.lemma}|{scene.sentence}", m.meaning)
                self._text_cache.put(f"exp:{m.surface}|{scene.sentence}", m.meaning)


class GeminiKeyFallback:
    """무료키 백엔드로 시도, 실패 시 쿨다운 동안 유료키로 전환 후 무료키 자동 복귀."""

    def __init__(self, free, paid, cooldown_sec: float = FREE_KEY_COOLDOWN_SEC):
        self._lock = threading.Lock()
        self._free = free
        self._paid = paid
        self._cooldown_sec = max(0.0, float(cooldown_sec))
        self._free_blocked_until = 0.0
        self._free_permanently_dead = False

    @property
    def _active(self):
        with self._lock:
            if self._paid is None:
                return self._free
            if self._free_permanently_dead:
                return self._paid
            if time.monotonic() < self._free_blocked_until:
                return self._paid
            return self._free

    def run(self, fn):
        with self._lock:
            use_paid = (self._paid is not None) and (
                self._free_permanently_dead or (time.monotonic() < self._free_blocked_until)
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
                    self._free_permanently_dead = True
                    print(f"무료키 인증 오류({e}) → 유료키로 영구 전환", file=sys.stderr)
                else:
                    reason = "할당량 제한(429)" if _is_quota_error(e) else f"에러: {e}"
                    self._free_blocked_until = time.monotonic() + self._cooldown_sec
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
    ):
        self._fb = GeminiKeyFallback(free, paid, cooldown_sec=cooldown_sec)

    def explain(self, word: str, sentence: str) -> str:
        return self._fb.run(lambda b: b.explain(word, sentence))

    def translate(self, sentence: str) -> str:
        return self._fb.run(lambda b: b.translate(sentence))

    def analyze_image(self, image) -> SceneAnalysis:
        return self._fb.run(lambda b: b.analyze_image(image))

    def analyze_text(self, sentence: str) -> SceneAnalysis:
        return self._fb.run(lambda b: b.analyze_text(sentence))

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


def _is_quota_error(e: Exception) -> bool:
    code = getattr(e, "code", None)
    msg = str(e).upper()
    return code == 429 or "429" in msg or "RESOURCE_EXHAUSTED" in msg or "RATE_LIMIT" in msg


def _is_auth_error(e: Exception) -> bool:
    code = getattr(e, "code", None)
    msg = str(e).upper()
    return code in (401, 403) or "API_KEY_INVALID" in msg or "PERMISSION_DENIED" in msg


def build_explainer() -> Explainer | None:
    """환경변수의 키로 Explainer 구성 (Gemini 우선 또는 LLM_BACKEND 설정에 따름)."""

    def _make_gemini(key: str | None) -> GeminiExplainer | None:
        if not key or not key.strip():
            return None
        try:
            return GeminiExplainer(key.strip())
        except Exception as e:
            print(f"Gemini 초기화 실패: {e}", file=sys.stderr)
            return None

    def _make_openai(key: str | None) -> OpenAICompatExplainer | None:
        if not key or not key.strip():
            return None
        try:
            return OpenAICompatExplainer(key.strip())
        except Exception as e:
            print(f"OpenAI 호환 백엔드 초기화 실패: {e}", file=sys.stderr)
            return None

    backend_pref = os.environ.get("LLM_BACKEND", LLM_BACKEND).strip().lower()
    gemini_free = _make_gemini(os.environ.get("GEMINI_API_KEY"))
    gemini_paid = _make_gemini(os.environ.get("GEMINI_API_KEY_PAID"))
    gemini_exp: Explainer | None = (
        GeminiFallbackExplainer(gemini_free, gemini_paid)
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
