"""OCR 전처리 — 로컬 오프라인 OCR(manga-ocr) 전용 2x 업스케일 + 대비 보정.

VLM(Gemini/OpenAI 비전) 경로에서는 2x 업스케일과 필터를 건너뛰고 크롭 원본을 전달한다.
"""

from PIL import Image, ImageFilter, ImageOps


def enhance(img: Image.Image) -> Image.Image:
    """로컬 오프라인 OCR(manga-ocr)용 2x 업스케일 + 대비 스트레치 + 언샤프 마스크."""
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


def prepare_ocr_image(img: Image.Image, *, for_vlm: bool = False) -> Image.Image:
    """엔진 유형별 이미지 전처리: VLM 경로는 원본 크롭 유지, 로컬 OCR 경로만 enhance() 적용."""
    if for_vlm:
        return img.convert("RGB")
    return enhance(img)
