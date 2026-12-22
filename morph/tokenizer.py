"""fugashi + unidic-lite 기반 일본어 형태소 분석 및 활용형 병합.

개선 사항:
1. unidic-lite 에서 미등록어/기호의 kana·lemma 가 '*' 로 반환되는 버그 수정
2. unidic lemma 에 붙는 동음이의/외래어 접미('プレイ-play' -> 'プレイ') 정제
3. 동사·형용사 활용형(예: '食べました' -> '食べ'+'まし'+'た', '美しくない' -> '美しく'+'ない')을
   하나의 어절 칩으로 병합하여 학습 편의성 향상
4. 원샷 LLM 결과와 동일한 인터페이스로 다루기 위해 meaning, is_punct 필드 지원
"""

from __future__ import annotations

import html
from dataclasses import dataclass

_PUNCT_POS = {"補助記号", "記号", "空白"}
_PUNCT_CHARS = set("。、！？…―─「」『』（）()[]【】〈〉《》・〜~！？!?,.:;\"'　 ")

# 용언(동사/형용사/형용동사) 뒤에 붙어 하나의 활용 어절을 이루는 연결조사 및 보조용언
_INFLECTION_PARTICLES = {"て", "で", "ば", "たら", "たり", "ちゃ", "じゃ", "ても", "でも", "ながら"}
_AUX_VERBS = {
    "いる", "てる", "でる", "ある", "おく", "とく", "どく",
    "みる", "しまう", "ちゃう", "じゃう", "いく", "くる",
    "あげる", "くれる", "もらう", "くださる", "いただく",
    "居る", "有る", "置く", "見る", "仕舞う", "行く", "来る",
}
_COLLOQUIAL_CONTRACTIONS = {"てる", "でる", "ちゃう", "じゃう", "とく", "どく", "てた", "でた", "ちゃった", "じゃった"}


@dataclass
class Morpheme:
    surface: str          # 표면형 (화면에 보이는 형태, 예: 食べました)
    lemma: str            # 기본형 (사전 표제어, 예: 食べる)
    reading: str          # 읽기 (히라가나, 예: たべました)
    pos: str              # 품사 대분류 (예: 動詞)
    meaning: str = ""     # 한국어 문맥 설명 또는 사전 뜻 (원샷 LLM / 사전 연동용)
    jlpt: str = ""        # JLPT 등급 (N1~N5 또는 기타, 원샷 LLM 연동용)
    is_punct: bool = False


_KATA_TO_HIRA_OFFSET = ord("ぁ") - ord("ァ")


def to_hiragana(s: str) -> str:
    """가타카나 읽기를 히라가나로 변환 (그 외 문자는 그대로)."""
    if not s:
        return ""
    out = []
    for ch in s:
        if "ァ" <= ch <= "ヶ":
            out.append(chr(ord(ch) + _KATA_TO_HIRA_OFFSET))
        else:
            out.append(ch)
    return "".join(out)


def is_punct_token(surface: str, pos: str = "") -> bool:
    """토큰이 구두점/기호/공백인지 판별."""
    if pos in _PUNCT_POS:
        return True
    s = (surface or "").strip()
    if not s:
        return True
    return all(ch in _PUNCT_CHARS for ch in s)


def _clean_feature(val: str | None) -> str:
    """unidic-lite 의 '*' 또는 빈 값을 빈 문자열로 정제."""
    if not val or val == "*":
        return ""
    return val.strip()


def _clean_lemma(lemma: str | None, fallback: str) -> str:
    """unidic lemma 의 부가 주석(예: '見る-일반', 'カード-card')을 제거."""
    cleaned = _clean_feature(lemma)
    if not cleaned:
        return fallback
    if "-" in cleaned and not cleaned.startswith("-"):
        base = cleaned.split("-", 1)[0].strip()
        if base:
            return base
    return cleaned


_tagger = None
_tagger_checked = False


def _get_tagger():
    global _tagger, _tagger_checked
    if not _tagger_checked:
        _tagger_checked = True
        try:
            import fugashi

            _tagger = fugashi.Tagger()  # unidic-lite 자동 사용
        except (ImportError, OSError, RuntimeError):
            _tagger = None
    return _tagger


def _should_merge_with_prev(prev: Morpheme, curr: Morpheme, curr_pos2: str) -> bool:
    """앞 토큰(용언 등)에 현재 토큰(조동사·연결조사·보조용언)을 합칠지 판단."""
    if prev.is_punct or curr.is_punct:
        return False

    # 1) 동사·형용사·형상사 뒤에 붙는 활용 요소
    if prev.pos in ("動詞", "形容詞", "形状詞"):
        # 조동사 (ます, た, だ, ない, たい, れる, られる, よう 등)
        if curr.pos == "助動詞":
            return True
        # 형용사성 부정/희망 보조용언 (美しく+ない, 食べて+ほしい 등: unidic 에서 形容詞-非自立可能)
        if curr.pos == "形容詞" and (
            curr_pos2 == "非自立可能" or curr.lemma in ("無い", "欲しい", "ない", "ほしい")
        ):
            return True
        # 연결조사 (て, で, ば, たら, ちゃ 등)
        if curr.pos == "助詞" and (
            curr_pos2 == "接続助詞" or curr.surface in _INFLECTION_PARTICLES
        ):
            return True
        # 활용 어미성 접미사 (さ, み, げ 등)
        if curr.pos == "接尾辞":
            return True
        # 보조동사: 앞이 연결형(て/で/ちゃ/じゃ)으로 끝나거나 구어 축약형(てる/ちゃう 등)일 때만 병합
        if curr.pos == "動詞" and (curr_pos2 == "非自立可能" or curr.lemma in _AUX_VERBS):
            if prev.surface.endswith(("て", "で", "ちゃ", "じゃ")):
                return True
            if curr.lemma in _COLLOQUIAL_CONTRACTIONS or curr.surface in _COLLOQUIAL_CONTRACTIONS:
                return True

    # 2) 명사(서변명사) + する 활용 (예: 勉強 + する -> 勉強する)
    return bool(prev.pos == "名詞" and curr.lemma in ("為る", "する") and curr.surface in ("する", "し", "さ", "せ", "すれ", "しろ", "せよ"))


def tokenize(
    text: str,
    merge_inflections: bool = True,
    drop_whitespace: bool = True,
) -> list[Morpheme]:
    """일본어 문장을 형태소(또는 활용 병합된 어절) 리스트로 분석."""
    if not text or not text.strip():
        return []

    tagger = _get_tagger()
    if tagger is None:
        # fugashi 미설치 환경(모바일 등) 폴백: 단일 어절로 안전하게 반환
        stripped = text.strip()
        punct = is_punct_token(stripped)
        return [
            Morpheme(
                surface=stripped,
                lemma=stripped,
                reading=stripped,
                pos="補助記号" if punct else "名詞",
                is_punct=punct,
            )
        ]

    raw_items: list[tuple[Morpheme, str]] = []
    for node in tagger(text):
        surface = node.surface
        if not surface:
            continue
        f = node.feature
        pos1 = _clean_feature(getattr(f, "pos1", None))
        pos2 = _clean_feature(getattr(f, "pos2", None))

        if drop_whitespace and (pos1 == "空白" or not surface.strip()):
            continue

        lemma = _clean_lemma(getattr(f, "lemma", None), surface)
        kana = (
            _clean_feature(getattr(f, "kana", None))
            or _clean_feature(getattr(f, "pron", None))
            or surface
        )
        reading = to_hiragana(kana)
        punct = is_punct_token(surface, pos1)
        raw_items.append(
            (
                Morpheme(
                    surface=surface,
                    lemma=lemma,
                    reading=reading,
                    pos=pos1 or ("補助記号" if punct else ""),
                    is_punct=punct,
                ),
                pos2,
            )
        )

    if not merge_inflections or not raw_items:
        return [m for m, _ in raw_items]

    merged: list[Morpheme] = []
    for morph, pos2 in raw_items:
        if merged and _should_merge_with_prev(merged[-1], morph, pos2):
            prev = merged[-1]
            if prev.pos == "名詞" and morph.lemma in ("為る", "する"):
                prev.lemma = f"{prev.lemma}する"
                prev.pos = "動詞"
            prev.surface += morph.surface
            prev.reading += morph.reading
        else:
            merged.append(morph)

    return merged


def has_kanji(text: str) -> bool:
    """텍스트에 한자가 포함되어 있는지 판별."""
    return any("\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf" for ch in text)


def is_valid_reading(surface: str, reading: str) -> bool:
    """표면형에 대한 유효한 비한자(가나) 읽기인지 검증."""
    rd = (reading or "").strip()
    if not rd or rd == "*" or rd == surface:
        return False
    has_kana = False
    for ch in rd:
        if "ぁ" <= ch <= "ゖ" or "ァ" <= ch <= "ヺ" or "ｦ" <= ch <= "ﾝ" and ch != "ｰ":
            has_kana = True
        elif ch not in "ーｰ・ゝゞヽヾﾞﾟ\u3099\u309a":
            return False
    return has_kana


def _locate_tokens_in_sentence(
    sentence: str,
    tokens: list[Morpheme],
) -> list[tuple[int, int, Morpheme]]:
    """토큰 목록을 원문 내 (start, end, morph) 스팬 목록으로 정렬 매핑."""
    located: list[tuple[int, int, Morpheme]] = []
    pos = 0
    for tok in tokens:
        surf = getattr(tok, "surface", "") or ""
        if not surf:
            continue
        idx = sentence.find(surf, pos)
        if idx == -1:
            continue
        end = idx + len(surf)
        located.append((idx, end, tok))
        pos = end
    return located


def _reading_from_located_span(
    located: list[tuple[int, int, Morpheme]],
    start: int,
    end: int,
    expected_surface: str,
) -> str:
    """원문 [start, end) 구간과 정확히 일치하는 연속 토큰들의 읽기를 결합."""
    matched = [tok for s, e, tok in located if s >= start and e <= end]
    if not matched:
        return ""
    if "".join(t.surface for t in matched) != expected_surface:
        return ""
    parts = []
    for tok in matched:
        rd = (getattr(tok, "reading", "") or "").strip()
        parts.append(rd if rd and rd != "*" else tok.surface)
    return to_hiragana("".join(parts))


def backfill_morph_readings(sentence: str, morphs: list[Morpheme]) -> list[Morpheme]:
    """원샷 LLM이 읽기를 누락하거나 한자 그대로(r==s) 반환한 항목을 로컬 토크나이저로 보완."""
    if not morphs:
        return morphs
    needs_fix = [
        m for m in morphs
        if has_kanji(getattr(m, "surface", "") or "")
        and not is_valid_reading(m.surface, to_hiragana(getattr(m, "reading", "") or ""))
    ]
    if not needs_fix:
        return morphs

    located = _locate_tokens_in_sentence(sentence, tokenize(sentence)) if sentence else []
    search_pos = 0
    for m in morphs:
        surf = getattr(m, "surface", "") or ""
        if not surf:
            continue
        idx = sentence.find(surf, search_pos) if sentence else -1
        if idx == -1 and sentence:
            idx = sentence.find(surf)
        if idx != -1 and idx >= search_pos:
            search_pos = idx + len(surf)
        if not has_kanji(surf):
            continue
        cur_reading = to_hiragana((getattr(m, "reading", "") or "").strip())
        if is_valid_reading(surf, cur_reading):
            m.reading = cur_reading
            continue

        candidate = ""
        if idx != -1 and located:
            candidate = _reading_from_located_span(located, idx, idx + len(surf), surf)
        if not is_valid_reading(surf, candidate):
            surf_tokens = tokenize(surf)
            candidate = to_hiragana(
                "".join(
                    (t.reading if t.reading and t.reading != "*" else t.surface)
                    for t in surf_tokens
                )
            )
        if is_valid_reading(surf, candidate):
            m.reading = candidate
    return morphs


def _collect_reading_spans(
    sentence: str,
    morphs: list[Morpheme],
    occupied: list[bool],
) -> list[tuple[int, int, str]]:
    """원문에서 아직 점유되지 않은 한자 단어의 (start, end, reading) 스팬 수집."""
    spans: list[tuple[int, int, str]] = []
    curr_pos = 0
    for m in morphs:
        surf = getattr(m, "surface", "") or ""
        if not surf:
            continue
        idx = sentence.find(surf, curr_pos)
        while idx != -1 and any(occupied[idx : idx + len(surf)]):
            idx = sentence.find(surf, idx + 1)
        if idx == -1:
            search_from = 0
            while True:
                cand = sentence.find(surf, search_from)
                if cand == -1:
                    break
                if not any(occupied[cand : cand + len(surf)]):
                    idx = cand
                    break
                search_from = cand + 1
        if idx == -1:
            continue
        if idx >= curr_pos:
            curr_pos = idx + len(surf)
        reading = to_hiragana((getattr(m, "reading", "") or "").strip())
        if has_kanji(surf) and is_valid_reading(surf, reading):
            end = idx + len(surf)
            for i in range(idx, end):
                occupied[i] = True
            spans.append((idx, end, reading))
    return spans


def _render_sentence_with_readings(
    sentence: str,
    morphs: list[Morpheme],
    format_kanji_token,
) -> str:
    if not sentence:
        return ""
    if not has_kanji(sentence):
        return html.escape(sentence)

    occupied = [False] * len(sentence)
    spans = _collect_reading_spans(sentence, morphs or [], occupied)

    # 유효한 LLM 읽기는 보존하고, 미매칭·누락·무효 읽기 한자 구간만 로컬 토크나이저로 보충
    if any(has_kanji(ch) and not occupied[i] for i, ch in enumerate(sentence)):
        # 로컬 토큰은 원문 순서가 확정되어 있다. 겹친 토큰을 뒤의 동형어로 옮기지 않는다.
        for merge in (True, False):
            partial = False
            tokens = tokenize(sentence, merge_inflections=merge)
            for start, end, token in _locate_tokens_in_sentence(sentence, tokens):
                if not has_kanji(token.surface):
                    continue
                if any(occupied[start:end]):
                    # 활용형의 일부만 채워졌다면 남은 한자는 비병합 토큰으로 보충한다.
                    if any(not occupied[i] and has_kanji(sentence[i]) for i in range(start, end)):
                        partial = True
                    continue
                reading = to_hiragana((token.reading or "").strip())
                if is_valid_reading(token.surface, reading):
                    occupied[start:end] = [True] * (end - start)
                    spans.append((start, end, reading))
            if not partial:
                break

    if not spans:
        return html.escape(sentence)

    spans.sort(key=lambda item: item[0])
    pieces: list[str] = []
    curr_pos = 0
    for start, end, reading in spans:
        if start > curr_pos:
            pieces.append(html.escape(sentence[curr_pos:start]))
        pieces.append(format_kanji_token(html.escape(sentence[start:end]), html.escape(reading)))
        curr_pos = end

    if curr_pos < len(sentence):
        pieces.append(html.escape(sentence[curr_pos:]))

    return "".join(pieces) if pieces else html.escape(sentence)


def format_ruby_text(sentence: str, morphs: list[Morpheme]) -> str:
    """본문 문장에서 한자가 포함된 단어에 <ruby>표면형<rt>읽기</rt></ruby> 태그를 적용해 반환.

    한자가 없거나 읽기가 표면형과 동일한 단어, 또는 단순 기호/조사는 원형 그대로 유지.
    """
    return _render_sentence_with_readings(
        sentence,
        morphs,
        lambda surf, rd: f"<ruby>{surf}<rt>{rd}</rt></ruby>",
    )


def format_inline_furigana(sentence: str, morphs: list[Morpheme]) -> str:
    """Qt QLabel RichText 호환 인라인 후리가나 HTML 생성 (한자 단어 뒤에 (읽기) 표시)."""
    rendered = _render_sentence_with_readings(
        sentence,
        morphs,
        lambda surf, rd: f"{surf}<span style='color:#8fb6ff;font-size:15px;'>({rd})</span>",
    )
    return rendered.replace("\n", "<br>")


def merge_morphemes(morphs: list[Morpheme]) -> Morpheme:
    """인접 형태소/단어 칩 목록을 하나의 구절(連語) Morpheme으로 병합."""
    valid = [m for m in morphs if getattr(m, "surface", "")]
    if not valid:
        return Morpheme(surface="", lemma="", reading="", pos="")
    if len(valid) == 1:
        return valid[0]

    surface = "".join(m.surface for m in valid)
    readings: list[str] = []
    for m in valid:
        rd = (getattr(m, "reading", "") or "").strip()
        readings.append(rd if rd and rd != "*" else m.surface)
    reading = "".join(readings)
    last_lemma = (getattr(valid[-1], "lemma", "") or "").strip() or valid[-1].surface
    lemma = "".join(m.surface for m in valid[:-1]) + last_lemma
    return Morpheme(
        surface=surface,
        lemma=lemma,
        reading=reading,
        pos="連語",
    )
