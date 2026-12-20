"""차세대 OCR 벤치마크 스크립트: Stockmark-OCR (0.8B) vs 기존 OCR 경로 비교.

만화·미연시 세로쓰기 스크린샷 폴더(이미지 + 동일 basename `.txt` 정답 파일) 대상으로
정규화 CER(문자 오류율), 평균 응답 지연(ms), 후리가나 혼입 의심 여부를 리포트한다.
기존 주력 OCR 경로는 강제 대체하지 않는 독립 검증 도구다.

사용 예:
    python scripts/bench_ocr.py --dataset ./samples/vertical --stockmark-url http://127.0.0.1:8081/v1
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import re
import sys
import time
import unicodedata
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import STOCKMARK_OCR_BASE_URL

STOCKMARK_PROMPT = "STMK OCR"
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_WHITESPACE_RE = re.compile(r"\s+")
_KANA_PAREN_RE = re.compile(r"[(\（]([ぁ-ゖァ-ヺー]{1,12})[)\）]")
_KANA_RUN_RE = re.compile(r"[ぁ-ゖ]{4,}")


def normalize_jp_text(text: str) -> str:
    """CER 계산용 일본어 정규화: NFKC + 공백·개행 제거."""
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", str(text))
    return _WHITESPACE_RE.sub("", norm).strip()


def levenshtein_distance(ref: str, hyp: str) -> int:
    """단일 행 롤링 배열 기반 레벤슈타인 편집 거리."""
    if ref == hyp:
        return 0
    if not ref:
        return len(hyp)
    if not hyp:
        return len(ref)
    prev = list(range(len(hyp) + 1))
    for i, rc in enumerate(ref, start=1):
        curr = [i] + [0] * len(hyp)
        for j, hc in enumerate(hyp, start=1):
            cost = 0 if rc == hc else 1
            curr[j] = min(
                prev[j] + 1,      # deletion
                curr[j - 1] + 1,  # insertion
                prev[j - 1] + cost,  # substitution
            )
        prev = curr
    return prev[-1]


def compute_cer(reference: str, hypothesis: str, *, normalize: bool = True) -> float:
    """정규화 문자 오류율(CER = 편집 거리 / 정답 길이) 계산."""
    ref = normalize_jp_text(reference) if normalize else (reference or "")
    hyp = normalize_jp_text(hypothesis) if normalize else (hypothesis or "")
    if not ref:
        return 0.0 if not hyp else 1.0
    return levenshtein_distance(ref, hyp) / float(len(ref))


def detect_furigana_leak(reference: str, hypothesis: str) -> bool:
    """후리가나(루비) 본문 혼입 의심 휴리스틱.

    - 정답에 없는 괄호 가나 `漢字(かんじ)` 형태가 출력에 존재하거나
    - 출력이 정답보다 길고, 정답에 없는 연속 히라가나(4자 이상)가 삽입된 경우 True.
    """
    ref_n = normalize_jp_text(reference)
    hyp_n = normalize_jp_text(hypothesis)
    if not hyp_n:
        return False
    for m in _KANA_PAREN_RE.findall(hypothesis or ""):
        if m not in (reference or ""):
            return True
    if len(hyp_n) > len(ref_n) + 2:
        for run in _KANA_RUN_RE.findall(hyp_n):
            if run not in ref_n:
                return True
    return False


def _encode_image_png_b64(image_path: Path) -> str:
    from PIL import Image

    with Image.open(image_path) as img:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def call_stockmark_ocr(
    image_path: Path,
    *,
    base_url: str = STOCKMARK_OCR_BASE_URL,
    model: str = "stockmark-ocr-0.8b",
    timeout_sec: float = 30.0,
) -> tuple[str, float]:
    """OpenAI 호환 `llama.cpp` 엔드포인트로 Stockmark-OCR(고정 프롬프트 `STMK OCR`) 호출."""
    b64 = _encode_image_png_b64(image_path)
    payload = {
        "model": model,
        "temperature": 0.0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": STOCKMARK_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64}"},
                    },
                ],
            }
        ],
    }
    url = f"{base_url.rstrip('/')}/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        obj = json.loads(resp.read().decode("utf-8"))
    latency_ms = (time.perf_counter() - t0) * 1000.0
    choices = obj.get("choices") or []
    text = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
    return text, latency_ms


@dataclass
class SampleResult:
    file: str
    engine: str
    cer: float
    latency_ms: float
    furigana_leak: bool
    hypothesis: str = ""
    error: str = ""


@dataclass
class BenchSummary:
    engine: str
    count: int = 0
    avg_cer: float = 0.0
    avg_latency_ms: float = 0.0
    furigana_leak_count: int = 0
    error_count: int = 0
    results: list[SampleResult] = field(default_factory=list)


def benchmark_folder(
    dataset_dir: Path,
    engines: dict[str, Callable[[Path], tuple[str, float]]],
) -> dict[str, BenchSummary]:
    """폴더 내 (이미지, .txt 정답) 쌍을 엔진별로 평가해 요약 반환."""
    pairs: list[tuple[Path, str]] = []
    for p in sorted(dataset_dir.iterdir()):
        if p.suffix.lower() not in _IMAGE_EXTS:
            continue
        gt_path = p.with_suffix(".txt")
        if not gt_path.is_file():
            continue
        pairs.append((p, gt_path.read_text(encoding="utf-8")))

    summaries: dict[str, BenchSummary] = {}
    for eng_name, run_fn in engines.items():
        summary = BenchSummary(engine=eng_name)
        for img_path, gt in pairs:
            try:
                hyp, lat_ms = run_fn(img_path)
                cer = compute_cer(gt, hyp)
                leak = detect_furigana_leak(gt, hyp)
                summary.results.append(
                    SampleResult(
                        file=img_path.name,
                        engine=eng_name,
                        cer=cer,
                        latency_ms=lat_ms,
                        furigana_leak=leak,
                        hypothesis=hyp,
                    )
                )
            except Exception as e:  # noqa: BLE001
                summary.results.append(
                    SampleResult(
                        file=img_path.name,
                        engine=eng_name,
                        cer=1.0,
                        latency_ms=0.0,
                        furigana_leak=False,
                        error=str(e),
                    )
                )
        summary.count = len(summary.results)
        if summary.count:
            ok_results = [r for r in summary.results if not r.error]
            summary.error_count = summary.count - len(ok_results)
            summary.avg_cer = sum(r.cer for r in summary.results) / summary.count
            summary.avg_latency_ms = (
                sum(r.latency_ms for r in ok_results) / len(ok_results) if ok_results else 0.0
            )
            summary.furigana_leak_count = sum(1 for r in summary.results if r.furigana_leak)
        summaries[eng_name] = summary
    return summaries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stockmark-OCR vs 기존 OCR 세로쓰기 벤치마크")
    parser.add_argument("--dataset", type=Path, required=True, help="이미지 + .txt 정답 폴더")
    parser.add_argument("--stockmark-url", default=STOCKMARK_OCR_BASE_URL)
    parser.add_argument("--stockmark-model", default="stockmark-ocr-0.8b")
    parser.add_argument("--skip-baseline", action="store_true")
    parser.add_argument("--json", action="store_true", help="JSON 출력")
    args = parser.parse_args(argv)

    if not args.dataset.is_dir():
        print(f"데이터셋 폴더 없음: {args.dataset}", file=sys.stderr)
        return 1

    engines: dict[str, Callable[[Path], tuple[str, float]]] = {
        "stockmark-ocr": lambda p: call_stockmark_ocr(
            p, base_url=args.stockmark_url, model=args.stockmark_model
        )
    }
    if not args.skip_baseline:
        from PIL import Image
        from ocr import build_ocr

        baseline = build_ocr()

        def _run_base(p: Path) -> tuple[str, float]:
            with Image.open(p) as im:
                t0 = time.perf_counter()
                txt = baseline.ocr(im.convert("RGB")) or ""
                lat = (time.perf_counter() - t0) * 1000.0
            return txt, lat

        engines["baseline-ocr"] = _run_base

    summaries = benchmark_folder(args.dataset, engines)
    for name, s in summaries.items():
        for r in s.results:
            if r.error:
                print(f"[{name}] error {r.file}: {r.error}", file=sys.stderr)
    all_failed = bool(summaries) and all(
        s.count > 0 and s.error_count == s.count for s in summaries.values()
    )
    if args.json:
        print(
            json.dumps(
                {
                    k: {
                        "count": v.count,
                        "error_count": v.error_count,
                        "avg_cer": round(v.avg_cer, 4),
                        "avg_latency_ms": round(v.avg_latency_ms, 1),
                        "furigana_leak_count": v.furigana_leak_count,
                    }
                    for k, v in summaries.items()
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1 if all_failed else 0

    for name, s in summaries.items():
        print(
            f"[{name}] samples={s.count} | errors={s.error_count} | avg_cer={s.avg_cer:.4f} | "
            f"avg_latency={s.avg_latency_ms:.1f}ms | furigana_leak={s.furigana_leak_count}"
        )
    return 1 if all_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
