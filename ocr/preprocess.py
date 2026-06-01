"""OCR 전처리 — 작은/흐린 글자 인식률을 싸게 올린다.

manga-ocr 에 넣기 전 2x 업스케일(작을 때) + 대비 보정.
"""

from PIL import Image, ImageOps


def enhance(img: Image.Image) -> Image.Image:
    img = img.convert("RGB")
    w, h = img.size
    # 작은 캡처는 2x 업스케일 (글자가 클수록 인식 정확)
    if max(w, h) < 1200:
        img = img.resize((w * 2, h * 2), Image.LANCZOS)
    # 저대비/흐린 텍스트 대비 스트레치 (상하위 1% 무시)
    img = ImageOps.autocontrast(img, cutoff=1)
    return img
