from .base import OcrEngine


class MangaOcrEngine(OcrEngine):
    """manga-ocr (kha-white) 래퍼. 미연시/만화 폰트·세로쓰기·후리가나 특화.

    첫 생성 시 transformer 모델(~400MB)을 받고 로드하므로 한 번만 만들어 재사용.
    """

    def __init__(self):
        from manga_ocr import MangaOcr

        self._mocr = MangaOcr()  # 모델 다운로드 + 로드 (최초 1회 느림)

    def ocr(self, image) -> str:
        from PIL import Image as PILImage

        from .preprocess import enhance
        from .segment import chunk_wide

        # MangaOcr.__call__ 은 파일 경로(str) 또는 PIL.Image 를 받는다.
        if isinstance(image, str):
            image = PILImage.open(image)
        img = enhance(image)
        # 가로로 긴 캡처는 글자 사이에서 폭 분할 후 조각별 인식(긴 줄 한자 정확도 ↑)
        chunks = chunk_wide(img)
        if len(chunks) > 1:
            return "".join(self._mocr(c) for c in chunks)
        return self._mocr(img)
