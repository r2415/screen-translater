"""가로로 긴 캡처를 폭 방향으로 쪼갠다.

manga-ocr 는 입력을 고정 정사각으로 리사이즈하므로 가로로 긴(글자 많은) 이미지는
글자당 픽셀이 적어져 획 많은 한자가 뭉개진다. 적당한 가로비율 조각으로 나눠
각각 인식하면 디테일이 보존된다(실측: 긴 줄 통짜 오인식 → 분할 시 거의 정확).

극단 가로비율(기본 w/h > 9)일 때만 동작하고, 글자를 자르지 않도록 글자 사이
세로 여백(세로 그라디언트가 낮은 열)에서 절단한다. 세로쓰기는 대상 아님.
"""

from __future__ import annotations

import numpy as np
from PIL import Image


def chunk_wide(
    img: Image.Image,
    max_aspect: float = 9.0,
    target_aspect: float = 6.0,
    search_frac: float = 0.18,
) -> list[Image.Image]:
    """가로비율이 크면 글자 사이에서 폭 분할한 조각 리스트, 아니면 [원본]."""
    w, h = img.size
    if h < 1 or w / h <= max_aspect:
        return [img]

    n = max(2, round((w / h) / target_aspect))
    g = np.asarray(img.convert("L"), dtype=np.float32)
    col_act = np.abs(np.diff(g, axis=0)).sum(axis=0)  # 열별 세로 변화량 (글자=큼, 여백=작음)

    step = w / n
    cuts = [0]
    for k in range(1, n):
        center = int(step * k)
        win = max(1, int(step * search_frac))
        lo = max(cuts[-1] + 1, center - win)
        hi = min(w - 1, center + win)
        if hi <= lo:
            cut = center
        else:
            cut = lo + int(np.argmin(col_act[lo:hi]))  # 여백(최소 활동) 열에서 절단
        cuts.append(cut)
    cuts.append(w)

    chunks = []
    for i in range(len(cuts) - 1):
        a, b = cuts[i], cuts[i + 1]
        if b - a >= 4:
            chunks.append(img.crop((a, 0, b, h)))
    return chunks if len(chunks) > 1 else [img]
