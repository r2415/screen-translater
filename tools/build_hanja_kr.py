"""오프라인 한국어 한자 훈음 테이블(`dictionary/hanja_kr.json`) 생성 스크립트.

출처 및 라이선스:
1. libhangul `data/hanja/hanja.txt` (BSD-3-Clause, Copyright 2005,2006 Choe Hwanjin)
   https://github.com/libhangul/libhangul
2. NeoMindStd `HanjaDB` (`input/resource`, MIT License)
   https://github.com/NeoMindStd/HanjaDB
3. dahlia `shinjitai-table` (`shinjitai.json`, 일본 문화청 상용한자표 기반 신자체→구자체)
   https://github.com/dahlia/shinjitai-table
4. 선택적 보조 힌트: 로컬 `~/.jamdict/data/jamdict.db` 의 `korean_h` (다중 독음 우선순위 판별용)
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import unicodedata
import urllib.request
from pathlib import Path

LIBHANGUL_URL = (
    "https://raw.githubusercontent.com/libhangul/libhangul/"
    "23d2cd9d10d516d523d60c562dbcc7ea08139a09/data/hanja/hanja.txt"
)
HANJADB_URL = (
    "https://raw.githubusercontent.com/NeoMindStd/HanjaDB/"
    "ddcc4be3c3708a02c14b019c98ce478ca3185f3c/input/resource"
)
SHINJITAI_URL = (
    "https://raw.githubusercontent.com/dahlia/shinjitai-table/"
    "65fc03d9ad556d748d370c64d04c36d712df1708/shinjitai.json"
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent / "dictionary" / "hanja_kr.json"

EXTRA_VARIANTS: dict[str, str] = {
    "戸": "戶",
    "姉": "姊",
    "説": "說",
    "舎": "舍",
    "鋭": "銳",
    "既": "旣",
    "挿": "揷",
    "闘": "鬪",
    "剥": "剝",
    "舗": "鋪",
    "没": "沒",
    "麺": "麵",
    "踊": "踴",
    "惧": "懼",
    "揺": "搖",
    "遥": "遙",
    "禄": "祿",
    "祷": "禱",
    "桧": "檜",
    "巌": "巖",
    "掴": "摑",
    "槙": "槇",
    "焔": "焰",
    "痩": "瘦",
    "繋": "繫",
    "頬": "頰",
    "嘘": "噓",
    "噛": "嚙",
    "呑": "吞",
    "餅": "餠",
}

CURATED_OVERRIDES: dict[str, str] = {
    # 현대 한국어 대표 훈음 보정 (신자체/구자체 동시 등록)
    "金": "쇠 금",
    "食": "먹을 식",
    "楽": "즐길 락",
    "樂": "즐길 락",
    "秒": "초 초",
    "銃": "총 총",
    "薄": "엷을 박",
    "撮": "찍을 촬",
    "駅": "역 역",
    "驛": "역 역",
    "桜": "벚나무 앵",
    "櫻": "벚나무 앵",
    "純": "순수할 순",
    "騒": "떠들 소",
    "騷": "떠들 소",
    "訳": "번역할 역",
    "譯": "번역할 역",
    "誕": "태어날 탄",
    "本": "근본 본",
    "扱": "다룰 삽",
    "恋": "그리워할 련",
    "戀": "그리워할 련",
    "帰": "돌아갈 귀",
    "歸": "돌아갈 귀",
    "読": "읽을 독",
    "讀": "읽을 독",
    "体": "몸 체",
    "體": "몸 체",
    "姉": "손위 누이 자",
    "姊": "손위 누이 자",
    "挿": "꽂을 삽",
    "插": "꽂을 삽",
    "揷": "꽂을 삽",
    "麺": "국수 면",
    "麵": "국수 면",
    "麪": "국수 면",
    "闘": "싸울 투",
    "鬪": "싸울 투",
    "戸": "집 호",
    "戶": "집 호",
    "舎": "집 사",
    "舍": "집 사",
    "説": "말씀 설",
    "說": "말씀 설",
    "鋭": "날카로울 예",
    "銳": "날카로울 예",
    "既": "이미 기",
    "旣": "이미 기",
    "剥": "벗길 박",
    "剝": "벗길 박",
    "舗": "가게 포",
    "鋪": "가게 포",
    "没": "빠질 몰",
    "沒": "빠질 몰",
    "踊": "뛸 용",
    "踴": "뛸 용",
    "惧": "두려워할 구",
    "懼": "두려워할 구",
    "搾": "짤 착",
    "戻": "돌아올 려",
    "咲": "웃을 소",
    "裏": "속 리",
    "切": "끊을 절",
    "学": "배울 학",
    "學": "배울 학",
    "国": "나라 국",
    "國": "나라 국",
    "剣": "칼 검",
    "劍": "칼 검",
    "気": "기운 기",
    "氣": "기운 기",
    "売": "팔 매",
    "賣": "팔 매",
    "買": "살 매",
    "戦": "싸움 전",
    "戰": "싸움 전",
    "鉄": "쇠 철",
    "鐵": "쇠 철",
    "広": "넓을 광",
    "廣": "넓을 광",
    "悪": "나쁠 악",
    "惡": "나쁠 악",
    "絵": "그림 회",
    "繪": "그림 회",
    "辺": "가 변",
    "邊": "가 변",
    "声": "소리 성",
    "聲": "소리 성",
    "実": "열매 실",
    "實": "열매 실",
    "真": "참 진",
    "眞": "참 진",
    "変": "변할 변",
    "變": "변할 변",
    # 일본 국자(和製漢字)
    "働": "일할 동 (국자)",
    "枠": "틀 (국자)",
    "込": "넣을 (국자)",
    "畑": "밭 (국자)",
    "畠": "밭 (국자)",
    "辻": "네거리 (국자)",
    "峠": "고개 (국자)",
    "匂": "냄새 (국자)",
    "躾": "예절 (국자)",
    "榊": "비쭈기나무 (국자)",
    "凧": "연 (국자)",
    "雫": "물방울 (국자)",
    "噺": "이야기 (국자)",
    "腺": "샘 선 (국자)",
    "鋲": "압정 (국자)",
    "笹": "조릿대 (국자)",
    "栃": "칠엽수 (국자)",
    "凪": "잔잔할 (국자)",
    "杢": "목수 (국자)",
    "鰯": "정어리 (국자)",
    "鱈": "대구 (국자)",
}

_HANGUL_HUNEUM_RE = re.compile(r"^[가-힣\s·]+$")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_ALIAS_RE = re.compile(
    r"^([\u3400-\u9fff\uf900-\ufaff])"
    r"(?:의\s*(?:略字|本字|俗字|古字|正字|異體字|同字|訛字|通字)|[와과]\s*同字)"
)


def _fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "screen-translater/2.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _clean_huneum_phrase(phrase: str) -> str:
    cleaned = re.sub(r"\([^)]*\)", "", phrase).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if (
        cleaned
        and not _ASCII_LETTER_RE.search(cleaned)
        and _HANGUL_HUNEUM_RE.match(cleaned)
        and len(cleaned.split()) >= 2
    ):
        return cleaned
    return ""


def _parse_libhangul(text: str) -> dict[str, list[tuple[str, str]]]:
    entries: dict[str, list[tuple[str, str]]] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        snd, ch_raw, desc = parts[0].strip(), parts[1].strip(), parts[2].strip()
        ch = unicodedata.normalize("NFKC", ch_raw)
        if len(ch) != 1 or not desc:
            continue
        clean_candidates: list[str] = []
        for seg in re.split(r"[,;]", desc):
            clean = _clean_huneum_phrase(seg)
            if clean:
                clean_candidates.append(clean)
        if not clean_candidates:
            continue
        matched = next((p for p in clean_candidates if p.split()[-1] == snd), clean_candidates[0])
        lst = entries.setdefault(ch, [])
        if not any(s == snd and h == matched for s, h in lst):
            lst.append((snd, matched))
    return entries


def _parse_hanjadb(text: str) -> tuple[dict[str, list[tuple[str, str]]], dict[str, list[str]]]:
    entries: dict[str, list[tuple[str, str]]] = {}
    aliases: dict[str, list[str]] = {}
    for raw_line in text.splitlines():
        if "=" not in raw_line:
            continue
        ch_raw, rest = raw_line.split("=", 1)
        ch = ch_raw.strip()
        if len(ch) != 1:
            continue
        rest = re.sub(r"\(\d+\)\s*$", "", rest).strip()
        if not rest:
            continue
        for seg in re.split(r"[,;]", rest):
            part = seg.strip()
            if not part:
                continue
            m = _ALIAS_RE.match(part)
            if m and m.group(1) != ch:
                aliases.setdefault(ch, []).append(m.group(1))
                continue
            if _ASCII_LETTER_RE.search(part):
                break
            clean = _clean_huneum_phrase(part)
            if clean:
                snd = clean.split()[-1]
                lst = entries.setdefault(ch, [])
                if not any(s == snd and h == clean for s, h in lst):
                    lst.append((snd, clean))
    return entries, aliases


def _load_jamdict_hints() -> tuple[dict[str, list[str]], list[str], list[str]]:
    db_path = Path(os.path.expanduser("~/.jamdict/data/jamdict.db"))
    if not db_path.is_file():
        return {}, [], []
    conn = sqlite3.connect(str(db_path))
    try:
        kor_hints: dict[str, list[str]] = {}
        for lit, val in conn.execute(
            """
            SELECT c.literal, r.value
            FROM character c
            JOIN rm_group g ON g.cid = c.ID
            JOIN reading r ON r.gid = g.ID
            WHERE r.r_type = 'korean_h'
            """
        ):
            kor_hints.setdefault(lit, []).append(val)
        joyo_chars = [
            r[0]
            for r in conn.execute(
                "SELECT literal FROM character WHERE grade IN (1, 2, 3, 4, 5, 6, 8)"
            )
        ]
        all_chars = [r[0] for r in conn.execute("SELECT literal FROM character")]
        return kor_hints, joyo_chars, all_chars
    finally:
        conn.close()


def _pick_entry(
    entries: list[tuple[str, str]],
    kor_sounds: list[str],
) -> str:
    if not entries:
        return ""
    if kor_sounds:
        primary = kor_sounds[0]
        for snd, huneum in entries:
            if snd == primary and not _ASCII_LETTER_RE.search(huneum):
                return huneum
        for snd, huneum in entries:
            if snd in kor_sounds and not _ASCII_LETTER_RE.search(huneum):
                return huneum
    for _, huneum in entries:
        if not _ASCII_LETTER_RE.search(huneum):
            return huneum
    return ""


def _resolve_char(
    ch: str,
    libhangul: dict[str, list[tuple[str, str]]],
    hanjadb: dict[str, list[tuple[str, str]]],
    aliases: dict[str, list[str]],
    shinjitai: dict[str, list[str] | None],
    kor_hints: dict[str, list[str]],
) -> str:
    if ch in CURATED_OVERRIDES:
        return CURATED_OVERRIDES[ch]

    raw_cands: list[str] = []
    if ch in EXTRA_VARIANTS:
        raw_cands.append(EXTRA_VARIANTS[ch])
    if shinjitai.get(ch):
        raw_cands.extend(shinjitai[ch] or [])
    if ch in aliases:
        raw_cands.extend(aliases[ch])
    raw_cands.append(ch)
    nfkc = unicodedata.normalize("NFKC", ch)
    if nfkc != ch:
        raw_cands.append(nfkc)

    seen: set[str] = set()
    candidates: list[str] = []
    for c in raw_cands:
        if len(c) == 1 and c not in seen:
            seen.add(c)
            candidates.append(c)

    kor_sounds = kor_hints.get(ch, [])
    for c in candidates:
        if c in CURATED_OVERRIDES:
            return CURATED_OVERRIDES[c]
        picked = _pick_entry(libhangul.get(c, []), kor_sounds)
        if picked:
            return picked
        picked = _pick_entry(hanjadb.get(c, []), kor_sounds)
        if picked:
            return picked
    return ""


def build_table() -> dict[str, str]:
    libhangul = _parse_libhangul(_fetch_text(LIBHANGUL_URL))
    hanjadb, aliases = _parse_hanjadb(_fetch_text(HANJADB_URL))
    shinjitai = json.loads(_fetch_text(SHINJITAI_URL))
    kor_hints, joyo_chars, jam_chars = _load_jamdict_hints()

    universe: set[str] = set()
    universe.update(CURATED_OVERRIDES.keys())
    universe.update(EXTRA_VARIANTS.keys())
    universe.update(shinjitai.keys())
    universe.update(libhangul.keys())
    universe.update(hanjadb.keys())
    universe.update(aliases.keys())
    universe.update(jam_chars)

    table: dict[str, str] = {}
    for ch in sorted(universe):
        if len(ch) != 1:
            continue
        val = _resolve_char(ch, libhangul, hanjadb, aliases, shinjitai, kor_hints)
        if val and not _ASCII_LETTER_RE.search(val):
            table[ch] = val

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(
        json.dumps(table, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
        encoding="utf-8",
    )

    print(f"Generated {OUTPUT_PATH} ({len(table)} entries)")
    if joyo_chars:
        hit = sum(1 for c in joyo_chars if c in table)
        miss = [c for c in joyo_chars if c not in table]
        pct = hit / len(joyo_chars) * 100.0
        print(f"Joyo coverage: {hit}/{len(joyo_chars)} ({pct:.1f}%)")
        if miss:
            print(f"Missing Joyo: {''.join(miss)}")
    sample = "裏切学国剣気恋桜駅食見体変広悪絵辺声実真鉄帰売読買楽戦金秒銃薄撮騒枠働込"
    print("Samples:", {c: table.get(c) for c in sample})
    return table


if __name__ == "__main__":
    build_table()
