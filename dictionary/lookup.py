"""오프라인 사전 조회 (jamdict = JMdict 단어 사전 + KANJIDIC2 한자 사전).

1. 한자 글자별 음독/훈독 + 한국어 음(korean_h) + 뜻(meanings).
2. 단어 표제어(lemma/surface)의 JMdict 사전 뜻 조회(오프라인/폴백 보조용).
DB(~/.jamdict/data/jamdict.db)는 tools/setup_jamdict_db.py 로 1회 설치.

캐시는 인스턴스별 dict — 성공/안정적 '없음'만 저장하고 일시적 예외는 저장하지 않아
(DB 잠금 등) 한 번 실패해도 복구 후 다시 조회된다.
"""

from __future__ import annotations

import json
import threading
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
    def __init__(self):
        from jamdict import Jamdict

        self._owner_tid = threading.get_ident()
        self._thread_local = threading.local()
        self._lock = threading.RLock()
        self._jam = Jamdict()  # ~/.jamdict/data/jamdict.db 자동 탐지
        self._kanji_cache: dict[str, dict | None] = {}
        self._word_cache: dict[str, str] = {}

    def _get_jam(self):
        if type(self._jam).__module__.startswith("unittest.mock"):
            return self._jam
        if threading.get_ident() == self._owner_tid:
            return self._jam
        jam = getattr(self._thread_local, "jam", None)
        if jam is None:
            from jamdict import Jamdict

            jam = Jamdict()
            self._thread_local.jam = jam
        return jam

    def available(self) -> bool:
        try:
            return bool(self._get_jam().is_available())
        except Exception:
            return False

    def kanji_info(self, ch: str) -> dict | None:
        """한 글자 → {literal, on, kun, korean, kr_huneum, meanings}. 없으면 None."""
        with self._lock:
            if ch in self._kanji_cache:
                return self._kanji_cache[ch]
        kr_huneum = lookup_kanji_kr(ch)
        try:
            res = self._get_jam().lookup(ch, lookup_chars=True, lookup_ne=False)
        except Exception:
            if kr_huneum:
                return {
                    "literal": ch,
                    "on": [],
                    "kun": [],
                    "korean": [],
                    "kr_huneum": kr_huneum,
                    "meanings": [],
                }
            return None  # 일시적 오류는 캐시하지 않음 (복구 후 재조회 가능)
        if not res.chars:
            if kr_huneum:
                info = {
                    "literal": ch,
                    "on": [],
                    "kun": [],
                    "korean": [],
                    "kr_huneum": kr_huneum,
                    "meanings": [],
                }
                with self._lock:
                    self._kanji_cache[ch] = info
                return info
            with self._lock:
                self._kanji_cache[ch] = None  # 안정적 '없음'은 캐시
            return None
        c = res.chars[0]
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
        except Exception:
            meanings = []
        info = {
            "literal": c.literal,
            "on": on,
            "kun": kun,
            "korean": kor,
            "kr_huneum": kr_huneum,
            "meanings": meanings,
        }
        with self._lock:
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
        if not query:
            return ""
        with self._lock:
            if query in self._word_cache:
                return self._word_cache[query]

        candidates = [query]
        if surface and surface.strip() and surface.strip() != query:
            candidates.append(surface.strip())

        jam = self._get_jam()
        for q in candidates:
            try:
                res = jam.lookup(q, lookup_chars=False, lookup_ne=False)
            except Exception:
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
                    with self._lock:
                        self._word_cache[query] = summary
                    return summary

        with self._lock:
            self._word_cache[query] = ""
        return ""

    def lookup_word_senses(self, lemma: str, surface: str = "", max_senses: int = 8) -> list[str]:
        """JMdict 에서 단어의 개별 뜻(sense) 목록을 반환 (WSD 다의어 해소 후보용)."""
        if max_senses <= 0:
            return []
        query = (lemma or surface).strip()
        if not query:
            return []
        candidates = [query]
        if surface and surface.strip() and surface.strip() != query:
            candidates.append(surface.strip())
        jam = self._get_jam()
        senses_out: list[str] = []
        seen: set[str] = set()
        for q in candidates:
            try:
                res = jam.lookup(q, lookup_chars=False, lookup_ne=False)
            except Exception:
                return []
            if res and getattr(res, "entries", None):
                for entry in res.entries[:3]:
                    for sense in getattr(entry, "senses", []):
                        glosses = [
                            str(g) for g in getattr(sense, "gloss", []) if str(g).strip()
                        ]
                        if glosses:
                            text = ", ".join(glosses[:3])
                            if text not in seen:
                                seen.add(text)
                                senses_out.append(text)
                        if len(senses_out) >= max_senses:
                            return senses_out
                if senses_out:
                    return senses_out
        return senses_out


def apply_wsd_to_morphs(
    morphs: list,
    sentence: str,
    dictionary: Dictionary | None,
    wsd=None,
    prev_sentence: str = "",
) -> dict[str, str]:
    """다의어(뜻 2개 이상) 칩에 WSD 1순위 뜻을 승격/하이라이트한다.

    반환값: {lemma: 선택된 1순위 뜻}. WSD 또는 사전 미사용 시 빈 dict 반환.
    """
    if dictionary is None or wsd is None or not getattr(wsd, "available", lambda: False)():
        return {}
    selected: dict[str, str] = {}
    lookup_senses = getattr(dictionary, "lookup_word_senses", None)
    if not callable(lookup_senses):
        return {}
    for m in morphs:
        if getattr(m, "is_punct", False):
            continue
        lemma = (getattr(m, "lemma", "") or getattr(m, "surface", "") or "").strip()
        surface = (getattr(m, "surface", "") or "").strip()
        if not lemma:
            continue
        if lemma in selected:
            best_sense = selected[lemma]
            if best_sense:
                if not (getattr(m, "meaning", "") or "").strip():
                    m.meaning = best_sense
                if hasattr(m, "wsd_sense"):
                    m.wsd_sense = best_sense
            continue
        senses = lookup_senses(lemma, surface)
        if len(senses) < 2:
            continue
        res = wsd.disambiguate(lemma, senses, sentence, prev_sentence=prev_sentence)
        if res is None:
            continue
        _idx, best_sense, _score = res
        if best_sense:
            selected[lemma] = best_sense
            if not (getattr(m, "meaning", "") or "").strip():
                m.meaning = best_sense
            if hasattr(m, "wsd_sense"):
                m.wsd_sense = best_sense
    return selected


def format_kanji_breakdown(text: str, dictionary: Dictionary | None = None) -> str:
    """한자 글자별 한국어 훈음(또는 음) + 음독 + 훈독 요약 문자열 생성 (영어 뜻 제외)."""
    if not text:
        return ""
    items: list[dict] = []
    if dictionary is not None:
        items = list(dictionary.kanji_breakdown(text) or [])
    else:
        seen: set[str] = set()
        for ch in text:
            if _is_kanji(ch) and ch not in seen:
                seen.add(ch)
                huneum = lookup_kanji_kr(ch)
                if huneum:
                    items.append(
                        {
                            "literal": ch,
                            "on": [],
                            "kun": [],
                            "korean": [],
                            "kr_huneum": huneum,
                        }
                    )

    lines: list[str] = []
    for k in items:
        huneum = (k.get("kr_huneum") or "").strip()
        kor = "/".join(k.get("korean") or [])
        kr_part = huneum if huneum else (f"음 {kor}" if kor else "")
        on = "/".join((k.get("on") or [])[:2])
        kun = "/".join((k.get("kun") or [])[:2])
        parts = [
            p
            for p in (
                kr_part,
                f"音 {on}" if on else "",
                f"訓 {kun}" if kun else "",
            )
            if p
        ]
        if parts:
            lines.append(f"{k['literal']}   " + "  ·  ".join(parts))
    return "\n".join(lines)


def enrich_morphs_kanji(morphs: list, dictionary: Dictionary | None = None) -> list:
    """형태소 리스트의 각 항목에 로컬 사전 한자 훈음/음독/훈독 요약을 채운다."""
    from morph.tokenizer import has_kanji

    for m in morphs:
        if getattr(m, "is_punct", False) or getattr(m, "kanji", ""):
            continue
        lemma = (getattr(m, "lemma", "") or "").strip()
        surface = (getattr(m, "surface", "") or "").strip()
        target = lemma if (lemma and has_kanji(lemma)) else (surface if has_kanji(surface) else "")
        if target:
            m.kanji = format_kanji_breakdown(target, dictionary)
    return morphs


def build_local_word_chips(
    sentence: str,
    dictionary: Dictionary | None = None,
) -> list:
    """로컬 형태소 분석(활용형 병합) + 한자 훈음/음독/훈독을 결합해 오버레이 칩용 리스트를 생성한다."""
    from morph.tokenizer import tokenize

    morphs = tokenize(sentence)
    return enrich_morphs_kanji(morphs, dictionary)
