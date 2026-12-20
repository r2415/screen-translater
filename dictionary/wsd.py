"""초경량 CPU ONNX 임베딩(cl-nagoya/ruri-v3-30m) 기반 다의어 해소(WSD) 및 의미 유사도 유틸.

설계 원칙 (Galaxy Book 4 Pro 16인치, 28W PL1 최적화):
- 지연 로드(lazy load): 첫 임베딩 요청 전까지 모델/세션을 메모리에 올리지 않는다.
- `onnxruntime` 세션 생성 시 `intra_op_num_threads` 상한(기본 4, 최대 4) 및 `inter_op_num_threads=1`을 강제해 발열/팬 소음을 억제한다.
- ONNX 모델 또는 `onnxruntime`/`tokenizers` 미설치 시 크래시 없이 기존 사전 순위/복습 순서로 즉시 폴백한다.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from config import WSD_ENABLED, WSD_ONNX_MODEL_PATH, WSD_ONNX_THREADS

DEFAULT_WSD_MODEL_NAME = "cl-nagoya/ruri-v3-30m"


def cosine_similarity(vec_a: list[float] | tuple[float, ...], vec_b: list[float] | tuple[float, ...]) -> float:
    """두 임베딩 벡터의 코사인 유사도 계산 ([-1.0, 1.0]). 길이 불일치·영벡터는 0.0 반환."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b):
        fa = float(a)
        fb = float(b)
        dot += fa * fb
        norm_a += fa * fa
        norm_b += fb * fb
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


class RuriEmbeddingBackend:
    """`cl-nagoya/ruri-v3-30m` ONNX 지연 로드 래퍼."""

    def __init__(
        self,
        model_path: str | Path | None = None,
        *,
        intra_op_threads: int = WSD_ONNX_THREADS,
        enabled: bool = WSD_ENABLED,
        embed_fn: Callable[[str], list[float] | None] | None = None,
    ):
        raw_path = WSD_ONNX_MODEL_PATH if model_path is None else str(model_path)
        self._model_path = Path(raw_path).expanduser() if raw_path else None
        self._intra_op_threads = max(1, min(4, int(intra_op_threads)))
        self._enabled = bool(enabled)
        self._embed_fn = embed_fn
        self._lock = threading.RLock()
        self._loaded = False
        self._unavailable = False
        self._session = None
        self._tokenizer = None
        self._vec_cache: dict[str, list[float]] = {}
        self.last_session_options: dict[str, int] = {}

    @property
    def intra_op_threads(self) -> int:
        return self._intra_op_threads

    def _ensure_loaded(self) -> bool:
        if not self._enabled:
            return False
        if self._embed_fn is not None:
            return True
        with self._lock:
            if self._loaded:
                return self._session is not None and self._tokenizer is not None
            if self._unavailable:
                return False
            if self._model_path is None or not self._model_path.is_file():
                self._unavailable = True
                self._loaded = True
                return False
            tok_path = self._model_path.parent / "tokenizer.json"
            if not tok_path.is_file():
                self._unavailable = True
                self._loaded = True
                return False
            try:
                import onnxruntime as ort
                from tokenizers import Tokenizer

                sess_opts = ort.SessionOptions()
                sess_opts.intra_op_num_threads = self._intra_op_threads
                sess_opts.inter_op_num_threads = 1
                self.last_session_options = {
                    "intra_op_num_threads": int(sess_opts.intra_op_num_threads),
                    "inter_op_num_threads": int(sess_opts.inter_op_num_threads),
                }
                session = ort.InferenceSession(
                    str(self._model_path),
                    sess_options=sess_opts,
                    providers=["CPUExecutionProvider"],
                )
                tokenizer = Tokenizer.from_file(str(tok_path))
                self._session = session
                self._tokenizer = tokenizer
                self._loaded = True
                return True
            except Exception:  # noqa: BLE001
                self._session = None
                self._tokenizer = None
                self._unavailable = True
                self._loaded = True
                return False

    def available(self) -> bool:
        """현재 임베딩 추론이 가능한지 여부 (미설치/비활성 시 False)."""
        if not self._enabled:
            return False
        if self._embed_fn is not None:
            return True
        with self._lock:
            if self._unavailable:
                return False
            if self._loaded:
                return self._session is not None and self._tokenizer is not None
            if self._model_path is None or not self._model_path.is_file():
                return False
            return (self._model_path.parent / "tokenizer.json").is_file()

    def encode(self, text: str) -> list[float] | None:
        """텍스트를 임베딩 벡터로 변환 (실패/미설치 시 None)."""
        clean = (text or "").strip()
        if not clean or not self._enabled:
            return None
        with self._lock:
            cached = self._vec_cache.get(clean)
            if cached is not None:
                return cached
        if not self._ensure_loaded():
            return None
        try:
            if self._embed_fn is not None:
                vec = self._embed_fn(clean)
                if vec is None:
                    return None
                out = [float(x) for x in vec]
            else:
                import numpy as np

                with self._lock:
                    enc = self._tokenizer.encode(clean)
                    input_ids = np.array([enc.ids], dtype=np.int64)
                    attention_mask = np.array([enc.attention_mask], dtype=np.int64)
                    feeds = {"input_ids": input_ids, "attention_mask": attention_mask}
                    input_names = {i.name for i in self._session.get_inputs()}
                    if "token_type_ids" in input_names:
                        feeds["token_type_ids"] = np.zeros_like(input_ids, dtype=np.int64)
                    outputs = self._session.run(None, feeds)
                hidden = outputs[0]
                # mean pooling
                mask = attention_mask[:, :, None].astype(np.float32)
                pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
                out = [float(x) for x in pooled[0].tolist()]
        except Exception:  # noqa: BLE001
            return None
        with self._lock:
            if len(self._vec_cache) > 2048:
                self._vec_cache.clear()
            self._vec_cache[clean] = out
        return out


class WordSenseDisambiguator:
    """오프라인 사전 다의어 후보(뜻 2개 이상)를 문맥 임베딩 코사인 유사도로 1순위 승격."""

    def __init__(self, backend: RuriEmbeddingBackend | None = None):
        self._backend = backend if backend is not None else RuriEmbeddingBackend()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wsd")

    @property
    def backend(self) -> RuriEmbeddingBackend:
        return self._backend

    def available(self) -> bool:
        return self._backend.available()

    def _get_sense_vec(self, lemma: str, sense: str) -> list[float] | None:
        return self._backend.encode(f"検索文書: {lemma} - {sense}")

    def disambiguate(
        self,
        lemma: str,
        senses: list[str],
        context_sentence: str,
        prev_sentence: str = "",
    ) -> tuple[int, str, float] | None:
        """가장 적합한 (원본 인덱스, 뜻 문자열, 유사도) 반환. 후보가 2개 미만이면 None."""
        clean_senses = [
            (i, s.strip()) for i, s in enumerate(senses or []) if s and s.strip()
        ]
        if len(clean_senses) < 2 or not self._backend.available():
            return None
        query_parts = [p.strip() for p in (prev_sentence, context_sentence) if p and p.strip()]
        if not query_parts:
            return None
        ctx_vec = self._backend.encode("検索クエリ: " + " ".join(query_parts))
        if ctx_vec is None:
            return None

        best_idx = -1
        best_sense = ""
        best_score = -2.0
        for orig_idx, sense in clean_senses:
            s_vec = self._get_sense_vec(lemma, sense)
            if s_vec is None:
                continue
            score = cosine_similarity(ctx_vec, s_vec)
            if score > best_score:
                best_score = score
                best_idx = orig_idx
                best_sense = sense
        if best_idx < 0:
            return None
        return best_idx, best_sense, best_score

    def disambiguate_async(
        self,
        lemma: str,
        senses: list[str],
        context_sentence: str,
        callback: Callable[[str, tuple[int, str, float] | None], None],
        *,
        prev_sentence: str = "",
    ) -> Future:
        """초기 단어 칩 렌더링 지연을 막기 위해 단일 워커 풀에서 비동기 WSD 수행."""

        def _worker() -> None:
            result = self.disambiguate(
                lemma, senses, context_sentence, prev_sentence=prev_sentence
            )
            try:
                callback(lemma, result)
            except Exception:  # noqa: BLE001
                pass

        return self._executor.submit(_worker)
