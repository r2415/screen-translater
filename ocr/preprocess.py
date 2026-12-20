"""OCR 전처리 — OLED HDR 톤매핑/정규화 훅 + 로컬 오프라인 OCR(manga-ocr) 전용 2x 업스케일 + 대비 보정.

VLM(Gemini/OpenAI 비전) 경로에서는 2x 업스케일과 필터를 건너뛰고 크롭 원본을 전달한다.
단, Galaxy Book 4 Pro 16인치 수동 HDR 환경에서 고휘도 영역이 날아가는 경우를 방어하기 위해
조건부 톤매핑/정규화 훅(`HDR_TONEMAP_MODE=auto|off`, 기본 `auto`)을 적용할 수 있다.
"""

from __future__ import annotations

import os

from PIL import Image, ImageFilter, ImageOps

from config import HDR_TONEMAP_MODE


def _resolve_hdr_mode(mode: str | None) -> str:
    raw = mode if mode is not None else os.environ.get("HDR_TONEMAP_MODE", HDR_TONEMAP_MODE)
    val = str(raw or "auto").strip().lower()
    return val if val in ("auto", "off") else "auto"


def tonemap_hdr_image(img: Image.Image, mode: str | None = None) -> Image.Image:
    """조건부 HDR 톤매핑/정규화 (Reinhard 소프트 하이라이트 압축).

    `mode="off"`면 원본 RGB를 그대로 반환한다.
    `mode="auto"`면 극단적 고휘도 픽셀(>= 250)이 과다하거나 동적 범위가 왜곡된 캡처에만
    부드러운 롤오프(x / (1 + alpha*x))와 선형 정규화를 적용해 일반 SDR 이미지는 손대지 않는다.
    """
    rgb = img.convert("RGB")
    if _resolve_hdr_mode(mode) == "off":
        return rgb

    try:
        # numpy 없이도 동작 가능하도록 히스토그램 기반 빠른 하이라이트 감지
        lum = rgb.convert("L")
        hist = lum.histogram()
        total = max(1, sum(hist))
        clipped_ratio = sum(hist[250:]) / float(total)
        # 하이라이트가 12% 미만이고 평균 휘도가 과도하지 않으면 일반 SDR로 간주해 무가공 반환
        mean_lum = sum(i * c for i, c in enumerate(hist)) / float(total)
        if clipped_ratio < 0.12 and mean_lum < 215.0:
            return rgb

        # LUT 기반 초저지연(CPU <1ms) Reinhard 유사 하이라이트 압축
        strength = 0.65 if clipped_ratio >= 0.25 else 0.45

        def _curve(v: int) -> int:
            x = v / 255.0
            # Reinhard rolloff normalized so 1.0 maps cleanly into [0, 0.94]
            mapped = (x * (1.0 + strength) / (1.0 + strength * x)) * 0.94
            return max(0, min(255, int(round(mapped * 255.0))))

        lut = [_curve(i) for i in range(256)] * 3
        return rgb.point(lut)
    except Exception:  # noqa: BLE001
        return rgb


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


def prepare_ocr_image(
    img: Image.Image,
    *,
    for_vlm: bool = False,
    hdr_mode: str | None = None,
) -> Image.Image:
    """엔진 유형별 이미지 전처리: 조건부 HDR 톤매핑 후 VLM은 원본 유지, 로컬 OCR만 enhance() 적용."""
    base = tonemap_hdr_image(img, mode=hdr_mode)
    if for_vlm:
        return base
    return enhance(base)
