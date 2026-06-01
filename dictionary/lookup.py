"""오프라인 사전 조회 (jamdict = JMdict + KANJIDIC2).

- 단어 뜻: 기본형(lemma)으로 JMdict 영어 뜻 (앞 1~2개 sense)
- 한자 풀이: 글자별 음독/훈독 + 한국어 음(korean_h) + 영어 뜻 (KANJIDIC2)

DB(~/.jamdict/data/jamdict.db)는 tools/setup_jamdict_db.py 로 1회 설치.
"""

from __future__ import annotations

from functools import lru_cache


def _is_kanji(ch: str) -> bool:
    return "一" <= ch <= "鿿" or "㐀" <= ch <= "䶿"


class Dictionary:
    def __init__(self):
        from jamdict import Jamdict

        self._jam = Jamdict()  # ~/.jamdict/data/jamdict.db 자동 탐지

    def available(self) -> bool:
        try:
            return self._jam.is_available()
        except Exception:
            return False

    @lru_cache(maxsize=4096)
    def word_gloss(self, lemma: str, max_senses: int = 2) -> str:
        """기본형 → JMdict 영어 뜻 ('sense1 / sense2'). 없으면 빈 문자열."""
        try:
            res = self._jam.lookup(
                lemma, strict_lookup=True, lookup_chars=False, lookup_ne=False
            )
        except Exception:
            return ""
        if not res.entries:
            return ""
        parts = []
        for s in res.entries[0].senses[:max_senses]:
            g = "; ".join(str(x) for x in s.gloss)
            if g:
                parts.append(g)
        return " / ".join(parts)

    @lru_cache(maxsize=4096)
    def kanji_info(self, ch: str) -> dict | None:
        """한 글자 → {literal, on, kun, korean, meanings}. 없으면 None."""
        try:
            res = self._jam.lookup(ch, lookup_chars=True, lookup_ne=False)
        except Exception:
            return None
        if not res.chars:
            return None
        c = res.chars[0]
        on: list[str] = []
        kun: list[str] = []
        kor: list[str] = []
        for rmg in c.rm_groups:
            on += [r.value for r in rmg.on_readings]   # property, not method
            kun += [r.value for r in rmg.kun_readings]
            kor += [r.value for r in rmg.readings if r.r_type == "korean_h"]
        return {
            "literal": c.literal,
            "on": on,
            "kun": kun,
            "korean": kor,
            "meanings": c.meanings(english_only=True),
        }

    def kanji_breakdown(self, text: str) -> list[dict]:
        """문자열 안의 한자들을 순서대로(중복 제거) 글자별 정보 리스트로."""
        seen: set[str] = set()
        out: list[dict] = []
        for ch in text:
            if _is_kanji(ch) and ch not in seen:
                seen.add(ch)
                info = self.kanji_info(ch)
                if info:
                    out.append(info)
        return out
