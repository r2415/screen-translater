"""fugashi + unidic-lite 기반 일본어 형태소 분석.

각 형태소를 표면형/기본형/읽기/품사로 쪼개 사전 조회·표시에 쓴다.
"""

from dataclasses import dataclass

import fugashi


@dataclass
class Morpheme:
    surface: str   # 표면형 (화면에 보이는 형태, 예: 食べた)
    lemma: str     # 기본형 (사전 표제어, 예: 食べる)
    reading: str   # 읽기 (히라가나, 예: たべた)
    pos: str       # 품사 대분류 (예: 動詞)


_KATA_TO_HIRA_OFFSET = ord("ぁ") - ord("ァ")


def _to_hiragana(s: str) -> str:
    """가타카나 읽기를 히라가나로 변환 (그 외 문자는 그대로)."""
    out = []
    for ch in s:
        if "ァ" <= ch <= "ヶ":
            out.append(chr(ord(ch) + _KATA_TO_HIRA_OFFSET))
        else:
            out.append(ch)
    return "".join(out)


_tagger = None


def _get_tagger() -> fugashi.Tagger:
    global _tagger
    if _tagger is None:
        _tagger = fugashi.Tagger()  # unidic-lite 자동 사용
    return _tagger


def tokenize(text: str) -> list[Morpheme]:
    morphs: list[Morpheme] = []
    for node in _get_tagger()(text):
        f = node.feature
        lemma = getattr(f, "lemma", None) or node.surface
        # unidic-lite: kana=표면 읽기(가타카나), pron=발음. 없으면 표면형 사용.
        reading_kata = getattr(f, "kana", None) or getattr(f, "pron", None) or node.surface
        pos = getattr(f, "pos1", None) or ""
        morphs.append(
            Morpheme(
                surface=node.surface,
                lemma=lemma,
                reading=_to_hiragana(reading_kata),
                pos=pos,
            )
        )
    return morphs
