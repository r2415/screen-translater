from .base import OcrEngine


class MangaOcrEngine(OcrEngine):
    """manga-ocr (kha-white) 래퍼. 미연시/만화 폰트·세로쓰기·후리가나 특화.

    첫 생성 시 transformer 모델(~400MB)을 받고 로드하므로 한 번만 만들어 재사용.
    """

    def __init__(self):
        from manga_ocr import MangaOcr

        self._mocr = MangaOcr()  # 모델 다운로드 + 로드 (최초 1회 느림)

    def ocr(self, image) -> str:
        import os

        from PIL import Image as PILImage

        from .preprocess import enhance

        # MangaOcr.__call__ 은 파일 경로(str) 또는 PIL.Image 를 받는다.
        if isinstance(image, str):
            image = PILImage.open(image)
        img = enhance(image)
        # 줄 분할은 기본 OFF — 합성 테스트에서 정사각 리사이즈 왜곡으로 오히려 악화됨.
        # 실 캡처에서 실험하려면 OCR_SEGMENT=1 (env). 여러 줄일 때만 분할 인식.
        if os.environ.get("OCR_SEGMENT") == "1":
            from .segment import segment_lines

            lines = segment_lines(img)
            if len(lines) > 1:
                return "".join(self._mocr(ln) for ln in lines)
        return self._mocr(img)
