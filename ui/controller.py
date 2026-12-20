"""오버레이 프레젠테이션 상태 컨트롤러 (순수 Python — Qt/PySide6 의존성 0%).

향후 PySide6 오버레이 위젯을 Slint 또는 외부 HUD + Tauri v2 로 교체할 때
비즈니스 로직(히스토리, 2단계 스트리밍 상태 전이, 칩 필터링/병합, 단어 저장 payload)을
수정 없이 재사용할 수 있도록 분리한 계층이다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from morph.tokenizer import Morpheme, merge_morphemes
from review.store import Saved

PUNCT_POS = {"補助記号", "記号", "空白"}
SINGLE_CHAR_PARTICLES = {"の", "が", "は", "を", "に", "で", "と", "も", "へ", "か", "や"}


def filter_display_morphs(morphs: list) -> list:
    """구두점과 1글자 단순 조사를 제외한 표시용 칩 목록 반환 (모두 제외되면 원본 유지)."""
    filtered = [
        m
        for m in morphs
        if not getattr(m, "is_punct", False)
        and getattr(m, "pos", "") not in PUNCT_POS
        and not (
            len(getattr(m, "surface", "")) == 1
            and (
                getattr(m, "pos", "") == "助詞"
                or getattr(m, "pos", "").startswith("助詞")
                or getattr(m, "surface", "") in SINGLE_CHAR_PARTICLES
            )
        )
    ]
    return filtered if filtered else list(morphs)


def is_detailed_explanation(text: str) -> bool:
    """[핵심] / [문맥] / [한자] 태그가 포함된 상세 설명인지 판별."""
    return any(tag in (text or "") for tag in ("[핵심]", "[문맥]", "[한자]"))


@dataclass
class OverlayState:
    """오버레이 UI의 직렬화 가능한 상태 스냅샷."""

    sentence: str = ""
    translation: str = ""
    partial_sentence: str = ""
    stream_chips_sentence: str = ""
    is_loading: bool = False
    cancelled: bool = False
    show_furigana: bool = False
    auto_watch: bool = False
    selected_idx: int = -1
    history_idx: int = -1
    history: list[dict] = field(default_factory=list)
    current_morphs: list = field(default_factory=list)


class OverlayController:
    """순수 Python 오버레이 상태 머신."""

    def __init__(self, max_history: int = 10):
        self._max_history = max(1, int(max_history))
        self.state = OverlayState()
        self.display_morphs: list = []

    # ---------- 속성 편의 접근 ----------
    @property
    def history(self) -> list[dict]:
        return self.state.history

    @property
    def history_idx(self) -> int:
        return self.state.history_idx

    # ---------- 로딩 / 취소 ----------
    def begin_loading(self) -> None:
        self.state.is_loading = True
        self.state.cancelled = False
        self.state.partial_sentence = ""
        self.state.stream_chips_sentence = ""

    def cancel(self) -> bool:
        """활성(로딩 또는 스트리밍) 상태였으면 취소 처리하고 True 반환."""
        was_active = self.state.is_loading or bool(self.state.stream_chips_sentence)
        if was_active:
            self.state.cancelled = True
            self.state.is_loading = False
        self.state.stream_chips_sentence = ""
        return was_active

    # ---------- 스트리밍 & 결과 전이 ----------
    def apply_sentence_chips(self, text: str, morphs: list) -> bool:
        if self.state.cancelled or not (text or "").strip():
            return False
        self.state.is_loading = False
        self.state.partial_sentence = text
        self.state.stream_chips_sentence = text
        self.state.sentence = text
        self.state.current_morphs = list(morphs)
        self.state.selected_idx = -1
        self.display_morphs = filter_display_morphs(morphs)
        return True

    def apply_partial_translation(self, sentence: str, translation: str) -> bool:
        if self.state.cancelled or not (self.state.is_loading or self.state.stream_chips_sentence):
            return False
        if sentence and self.state.stream_chips_sentence != sentence:
            self.state.partial_sentence = sentence
        if translation:
            self.state.translation = translation
        return True

    def apply_result(
        self,
        text: str,
        morphs: list,
        rect=None,
        translation: str = "",
        *,
        from_history: bool = False,
    ) -> dict:
        """결과 반영 및 히스토리 적재. 반환 dict는 UI 렌더링 힌트(`accepted`, `reuse_chips`)."""
        if self.state.cancelled and not from_history:
            self.state.is_loading = False
            self.state.cancelled = False
            self.state.stream_chips_sentence = ""
            return {"accepted": False, "reuse_chips": False}

        incoming_has_meta = any(
            getattr(m, "meaning", "") or getattr(m, "jlpt", "") for m in morphs
        )
        current_has_meta = any(
            getattr(m, "meaning", "") or getattr(m, "jlpt", "")
            for m in self.state.current_morphs
        )
        reuse_chips = (
            (not from_history)
            and bool(self.state.stream_chips_sentence)
            and (self.state.stream_chips_sentence == text)
            and bool(self.display_morphs)
            and not (incoming_has_meta and not current_has_meta)
        )
        self.state.is_loading = False
        self.state.cancelled = False
        self.state.partial_sentence = ""
        self.state.stream_chips_sentence = ""
        self.state.sentence = text
        self.state.translation = (translation or "").strip()
        if not reuse_chips:
            self.state.current_morphs = list(morphs)
            self.display_morphs = filter_display_morphs(morphs)
            self.state.selected_idx = -1

        if not from_history and (text or "").strip():
            entry = {
                "text": text,
                "morphs": list(self.state.current_morphs),
                "rect": rect,
                "translation": translation,
            }
            if self.state.history and self.state.history[-1]["text"] == text:
                self.state.history[-1] = entry
            else:
                self.state.history.append(entry)
                if len(self.state.history) > self._max_history:
                    self.state.history = self.state.history[-self._max_history :]
            self.state.history_idx = len(self.state.history) - 1

        return {"accepted": True, "reuse_chips": reuse_chips}

    # ---------- 히스토리 탐색 ----------
    def get_last_history(self) -> dict | None:
        if not self.state.history:
            return None
        self.state.history_idx = len(self.state.history) - 1
        return self.state.history[self.state.history_idx]

    def get_prev_history(self) -> dict | None:
        if not self.state.history or self.state.history_idx <= 0:
            return None
        self.state.history_idx -= 1
        return self.state.history[self.state.history_idx]

    def get_next_history(self) -> dict | None:
        if not self.state.history or self.state.history_idx >= len(self.state.history) - 1:
            return None
        self.state.history_idx += 1
        return self.state.history[self.state.history_idx]

    # ---------- 칩 선택 / 범위 병합 / 토글 ----------
    def select_chip(self, idx: int) -> Morpheme | None:
        if 0 <= idx < len(self.display_morphs):
            self.state.selected_idx = idx
            return self.display_morphs[idx]
        return None

    def select_range(self, start_idx: int, end_idx: int) -> tuple[int, int, Morpheme] | None:
        if not self.display_morphs:
            return None
        lo = max(0, min(start_idx, end_idx))
        hi = min(len(self.display_morphs) - 1, max(start_idx, end_idx))
        if lo == hi:
            self.state.selected_idx = lo
            return lo, hi, self.display_morphs[lo]
        merged = merge_morphemes(self.display_morphs[lo : hi + 1])
        return lo, hi, merged

    def toggle_furigana(self) -> bool:
        self.state.show_furigana = not self.state.show_furigana
        return self.state.show_furigana

    def toggle_auto_watch(self, enabled: bool | None = None) -> bool:
        self.state.auto_watch = (
            (not self.state.auto_watch) if enabled is None else bool(enabled)
        )
        return self.state.auto_watch

    def build_saved_entry(
        self,
        morph,
        *,
        base_word: str,
        reading: str,
        explanation: str = "",
        sentence: str | None = None,
    ) -> Saved:
        orig_surf = (getattr(morph, "surface", "") or "").strip()
        return Saved(
            lemma=base_word,
            surface=orig_surf or base_word,
            reading=reading,
            pos=getattr(morph, "pos", "") or "",
            gloss="",
            explanation=explanation,
            context=self.state.sentence if sentence is None else sentence,
            jlpt=getattr(morph, "jlpt", "") or "",
        )
