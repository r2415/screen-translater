"""OCR 전처리 — 작은/흐린 글자 인식률을 싸게 올린다.

manga-ocr 에 넣기 전 2x 업스케일(작을 때) + 대비 보정.
"""

from PIL import Image, ImageFilter, ImageOps


def enhance(img: Image.Image) -> Image.Image:
    img = img.convert("RGB")
    w, h = img.size
    # 작은 캡처는 2x 업스케일 (글자가 클수록 인식 정확). Pillow 10+ Resampling 호환.
    if max(w, h) < 1200:
        resample = getattr(Image, "Resampling", Image).LANCZOS
        img = img.resize((w * 2, h * 2), resample)
    # 저대비/흐린 텍스트 대비 스트레치 (상하위 1% 무시)
    img = ImageOps.autocontrast(img, cutoff=1)
    # 언샤프 마스크 — 복잡한 한자의 획 윤곽을 또렷하게 (획 많은 글자 오인식 ↓)
    img = img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=110, threshold=2))
    return img
