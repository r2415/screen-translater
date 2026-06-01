"""Phase 0 스파이크: 이미지 파일 하나로 OCR -> 형태소 분해 파이프라인 검증.

가장 어려운 의존성(manga-ocr=torch, fugashi=unidic-lite) 2개가 이 PC에서
실제로 도는지 GUI 전에 먼저 증명한다.

사용법:
    python spike.py <이미지경로>
"""

import sys

# 한국어 Windows 콘솔(cp949)에서 일본어 출력 시 UnicodeEncodeError 방지
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from ocr.manga import MangaOcrEngine
from morph.tokenizer import tokenize


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python spike.py <image_path>")
        return 1
    path = sys.argv[1]

    print("[1] manga-ocr 로드 중 (최초 1회 모델 ~400MB 다운로드)...")
    engine = MangaOcrEngine()

    print(f"[2] OCR: {path}")
    text = engine.ocr(path)
    print(f"    => {text!r}")

    print("[3] 형태소 분해 (fugashi + unidic-lite)")
    morphs = tokenize(text)
    print(f"    {len(morphs)}개 형태소:\n")
    print(f"    {'표면형':<12}{'읽기':<14}{'기본형':<12}품사")
    print(f"    {'-'*48}")
    for m in morphs:
        print(f"    {m.surface:<12}{m.reading:<14}{m.lemma:<12}{m.pos}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
