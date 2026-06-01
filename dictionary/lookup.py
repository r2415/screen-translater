"""오프라인 한자 풀이 (jamdict = KANJIDIC2).

한자 글자별 음독/훈독 + 한국어 음(korean_h) + 영어 뜻.
DB(~/.jamdict/data/jamdict.db)는 tools/setup_jamdict_db.py 로 1회 설치.

캐시는 인스턴스별 dict — 성공/안정적 '없음'만 저장하고 일시적 예외는 저장하지 않아
(DB 잠금 등) 한 번 실패해도 복구 후 다시 조회된다.
"""

from __future__ import annotations


def _is_kanji(ch: str) -> bool:
    return "一" <= ch <= "鿿" or "㐀" <= ch <= "䶿"


class Dictionary:
    def __init__(self):
        from jamdict import Jamdict

        self._jam = Jamdict()  # ~/.jamdict/data/jamdict.db 자동 탐지
        self._kanji_cache: dict[str, dict | None] = {}

    def available(self) -> bool:
        try:
            return self._jam.is_available()
        except Exception:
            return False

    def kanji_info(self, ch: str) -> dict | None:
        """한 글자 → {literal, on, kun, korean, meanings}. 없으면 None."""
        if ch in self._kanji_cache:
            return self._kanji_cache[ch]
        try:
            res = self._jam.lookup(ch, lookup_chars=True, lookup_ne=False)
        except Exception:
            return None  # 일시적 오류는 캐시하지 않음 (복구 후 재조회 가능)
        if not res.chars:
            self._kanji_cache[ch] = None  # 안정적 '없음'은 캐시
            return None
        c = res.chars[0]
        on: list[str] = []
        kun: list[str] = []
        kor: list[str] = []
        for rmg in c.rm_groups:
            on += [r.value for r in rmg.on_readings]   # property, not method
            kun += [r.value for r in rmg.kun_readings]
            kor += [r.value for r in rmg.readings if r.r_type == "korean_h"]
        info = {
            "literal": c.literal,
            "on": on,
            "kun": kun,
            "korean": kor,
            "meanings": c.meanings(english_only=True),
        }
        self._kanji_cache[ch] = info
        return info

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
