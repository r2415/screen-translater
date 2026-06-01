"""테스트용 합성 일본어 이미지 생성 (저작권 없는 자체 렌더 텍스트).

상용 미연시 스크린샷 대신 파이프라인 검증용으로 쓴다.
출력: docs/sample.png
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# cp949 콘솔에서 일본어 출력 시 깨짐/에러 방지
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TEXT = "彼女は決意を固めて教室を後にした。"
FONT = r"C:\Windows\Fonts\msgothic.ttc"
OUT = Path(__file__).resolve().parent.parent / "docs" / "sample.png"


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    font = ImageFont.truetype(FONT, 40)
    # 텍스트 박스 크기 측정
    tmp = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    box = tmp.textbbox((0, 0), TEXT, font=font)
    w, h = box[2] - box[0], box[3] - box[1]
    pad = 30
    img = Image.new("RGB", (w + pad * 2, h + pad * 2), "white")
    ImageDraw.Draw(img).text((pad - box[0], pad - box[1]), TEXT, font=font, fill="black")
    img.save(OUT)
    print(f"wrote {OUT}  ({TEXT})")


if __name__ == "__main__":
    main()
