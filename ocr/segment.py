"""가로쓰기 텍스트를 줄 단위로 분할.

manga-ocr 는 단일 텍스트 블록용이라 여러 줄을 한 번에 넣으면 정사각 리사이즈로
가로가 뭉개져 한자가 부정확해진다. 줄마다 따로 인식하면 디테일이 보존된다.

행별 '활동량'(가로 방향 밝기 변화량) 투영으로 글자 줄(활동 높음)과
줄 간격(활동 낮음)을 구분 — 단순 이진화보다 배경 그림에 덜 민감.
세로쓰기는 대상 아님(manga-ocr 가 세로는 자체 처리).
"""

from __future__ import annotations

import numpy as np
from PIL import Image


def segment_lines(
    img: Image.Image,
    activity_frac: float = 0.08,
    min_line_px: int = 8,
    merge_gap_px: int = 6,
    pad_px: int = 3,
) -> list[Image.Image]:
    """이미지를 줄 이미지 리스트로. 한 줄로 보이면 [원본] 그대로 반환."""
    g = np.asarray(img.convert("L"), dtype=np.float32)
    h = g.shape[0]
    if h < 2 * min_line_px:
        return [img]

    # 행별 가로 그라디언트 합 = 글자 있는 줄에서 큼
    row_act = np.abs(np.diff(g, axis=1)).sum(axis=1)
    peak = float(row_act.max())
    if peak <= 0:
        return [img]
    active = row_act > peak * activity_frac

    # 연속 활동 구간(밴드) 추출
    bands: list[list[int]] = []
    i = 0
    while i < h:
        if active[i]:
            j = i + 1
            while j < h and active[j]:
                j += 1
            bands.append([i, j])
            i = j
        else:
            i += 1
    if not bands:
        return [img]

    # 가까운 밴드 병합(줄 내부의 작은 틈은 한 줄로)
    merged = [bands[0]]
    for a, b in bands[1:]:
        if a - merged[-1][1] <= merge_gap_px:
            merged[-1][1] = b
        else:
            merged.append([a, b])

    lines = [(a, b) for a, b in merged if b - a >= min_line_px]
    if len(lines) <= 1:
        return [img]

    w = img.width
    return [img.crop((0, max(0, a - pad_px), w, min(h, b + pad_px))) for a, b in lines]
