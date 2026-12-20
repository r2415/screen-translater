"""오프라인 사전 조회 (jamdict = JMdict 단어 사전 + KANJIDIC2 한자 사전).

1. 한자 글자별 음독/훈독 + 한국어 음(korean_h) + 뜻(meanings).
2. 단어 표제어(lemma/surface)의 JMdict 사전 뜻 조회(오프라인/폴백 보조용).
DB(~/.jamdict/data/jamdict.db)는 tools/setup_jamdict_db.py 로 1회 설치.

캐시는 인스턴스별 dict — 성공/안정적 '없음'만 저장하고 일시적 예외는 저장하지 않아
(DB 잠금 등) 한 번 실패해도 복구 후 다시 조회된다.
"""

from __future__ import annotations

import json
import os
import sqlite3
import unicodedata
from pathlib import Path

_HANJA_KR_PATH = Path(__file__).resolve().parent / "hanja_kr.json"
_HANJA_KR_CACHE: dict[str, str] | None = None


def _load_hanja_kr() -> dict[str, str]:
    global _HANJA_KR_CACHE
    if _HANJA_KR_CACHE is None:
        try:
            raw = json.loads(_HANJA_KR_PATH.read_text(encoding="utf-8"))
            _HANJA_KR_CACHE = raw if isinstance(raw, dict) else {}
        except Exception:  # noqa: BLE001
            _HANJA_KR_CACHE = {}
    return _HANJA_KR_CACHE


def lookup_kanji_kr(ch: str) -> str:
    """오프라인 한국어 한자 훈음 조회 (예: '裏' -> '속 리', 일본 신자체 지원)."""
    if not ch or len(ch) != 1:
        return ""
    table = _load_hanja_kr()
    val = table.get(ch)
    if val:
        return val
    nfkc = unicodedata.normalize("NFKC", ch)
    if nfkc != ch:
        return table.get(nfkc, "")
    return ""


def _is_kanji(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf"


class Dictionary:
    def __init__(self, jam=None):
        self._jam = jam
        if self._jam is None:
            try:
                from jamdict import Jamdict

                self._jam = Jamdict()  # ~/.jamdict/data/jamdict.db 자동 탐지
            except Exception:  # noqa: BLE001
                self._jam = None
        self._jam_available: bool | None = None
        self._kanji_cache: dict[str, dict | None] = {}
        self._word_cache: dict[str, str] = {}

    def has_hanja_kr(self) -> bool:
        """내장 한국어 한자 훈음 테이블(dictionary/hanja_kr.json) 사용 가능 여부."""
        return bool(_load_hanja_kr())

    def available(self) -> bool:
        """jamdict SQLite DB가 실제로 존재하고 조회 가능한지 검증."""
        if self._jam_available is not None:
            return self._jam_available
        if self._jam is None:
            self._jam_available = False
            return False
        try:
            db_file = getattr(self._jam, "db_file", None)
            if db_file and db_file != ":memory:":
                if not os.path.isfile(db_file):
                    self._jam_available = False
                    return False
                uri = f"{Path(db_file).resolve().as_uri()}?mode=ro"
                conn = sqlite3.connect(uri, uri=True, timeout=0)
                try:
                    conn.execute("SELECT 1 FROM character LIMIT 1").fetchone()
                finally:
                    conn.close()
            ready = getattr(self._jam, "ready", None)
            if ready is not None:
                self._jam_available = bool(ready)
                return self._jam_available
            self._jam_available = bool(self._jam.is_available())
            return self._jam_available
        except sqlite3.OperationalError as exc:
            error_code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
            if error_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return False
            self._jam_available = False
            return False
        except Exception:  # noqa: BLE001
            self._jam_available = False
            return False

    @staticmethod
    def _kr_only_info(ch: str, kr_huneum: str) -> dict | None:
        if not kr_huneum:
            return None
        return {
            "literal": ch,
            "on": [],
            "kun": [],
            "korean": [],
            "kr_huneum": kr_huneum,
            "meanings": [],
        }

    def kanji_info(self, ch: str) -> dict | None:
        """한 글자 → {literal, on, kun, korean, kr_huneum, meanings}. 없으면 None."""
        if ch in self._kanji_cache:
            return self._kanji_cache[ch]
        kr_huneum = lookup_kanji_kr(ch)
        if not self.available():
            info = self._kr_only_info(ch, kr_huneum)
            if self._jam_available is False:
                self._kanji_cache[ch] = info
            return info
        try:
            if hasattr(self._jam, "get_char") and callable(self._jam.get_char):
                c = self._jam.get_char(ch)
            else:
                res = self._jam.lookup(ch, strict_lookup=True, lookup_chars=True, lookup_ne=False)
                c = res.chars[0] if getattr(res, "chars", None) else None
        except Exception:  # noqa: BLE001
            # jamdict 일시 오류/접근 불가 시에도 내장 한국어 훈음은 반환한다.
            return self._kr_only_info(ch, kr_huneum)
        if c is None:
            info = self._kr_only_info(ch, kr_huneum)
            self._kanji_cache[ch] = info
            return info
        if not kr_huneum and c.literal != ch:
            kr_huneum = lookup_kanji_kr(c.literal)
        on: list[str] = []
        kun: list[str] = []
        kor: list[str] = []
        for rmg in c.rm_groups:
            on += [r.value for r in rmg.on_readings]
            kun += [r.value for r in rmg.kun_readings]
            kor += [r.value for r in rmg.readings if r.r_type == "korean_h"]
        try:
            meanings = list(c.meanings(english_only=True))
        except Exception:  # noqa: BLE001
            meanings = []
        info = {
            "literal": c.literal,
            "on": on,
            "kun": kun,
            "korean": kor,
            "kr_huneum": kr_huneum,
            "meanings": meanings,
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

    def lookup_word(self, lemma: str, surface: str = "") -> str:
        """JMdict 에서 단어 뜻 조회 (최대 3개 의미 요약). 없으면 빈 문자열."""
        query = (lemma or surface).strip()
        if not query or not self.available():
            return ""
        if query in self._word_cache:
            return self._word_cache[query]

        candidates = [query]
        if surface and surface.strip() and surface.strip() != query:
            candidates.append(surface.strip())

        for q in candidates:
            try:
                res = self._jam.lookup(q, lookup_chars=False, lookup_ne=False)
            except Exception:  # noqa: BLE001
                return ""
            if res and getattr(res, "entries", None):
                senses_out: list[str] = []
                for entry in res.entries[:2]:
                    for sense in getattr(entry, "senses", [])[:3]:
                        glosses = [
                            str(g) for g in getattr(sense, "gloss", []) if str(g).strip()
                        ]
                        if glosses:
                            senses_out.append(", ".join(glosses[:3]))
                        if len(senses_out) >= 3:
                            break
                    if len(senses_out) >= 3:
                        break
                if senses_out:
                    summary = " / ".join(senses_out)
                    self._word_cache[query] = summary
                    return summary

        self._word_cache[query] = ""
        return ""
