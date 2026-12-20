"""작업 5 검증: Qt 무의존 OverlayController, HDR 톤매핑, HiDPI 변환, OCR 벤치마크 CER."""

from __future__ import annotations

import subprocess
import sys
import unittest

from PIL import Image

from morph.tokenizer import Morpheme
from ocr.preprocess import tonemap_hdr_image
from scripts.bench_ocr import compute_cer, detect_furigana_leak, normalize_jp_text
from ui.controller import OverlayController


class UiControllerAndBenchOcrTests(unittest.TestCase):
    def test_overlay_controller_has_no_qt_dependency(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from ui.controller import OverlayController; "
                "assert not any(m.startswith('PySide6') for m in sys.modules)",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_overlay_controller_streaming_history_and_merge(self) -> None:
        ctrl = OverlayController(max_history=3)
        m1 = Morpheme(surface="私", lemma="私", reading="わたし", pos="代名詞")
        mp = Morpheme(surface="は", lemma="は", reading="は", pos="助詞")
        m2 = Morpheme(surface="学生", lemma="学生", reading="がくせい", pos="名詞")

        ctrl.begin_loading()
        self.assertTrue(ctrl.state.is_loading)
        self.assertTrue(ctrl.apply_sentence_chips("私は学生", [m1, mp, m2]))
        self.assertEqual([m.surface for m in ctrl.display_morphs], ["私", "学生"])

        out = ctrl.apply_result("私は学生", [m1, mp, m2], translation="나는 학생이다")
        self.assertTrue(out["accepted"])
        self.assertTrue(out["reuse_chips"])

        # 범위 병합
        rng = ctrl.select_range(0, 1)
        self.assertIsNotNone(rng)
        lo, hi, merged = rng  # type: ignore[misc]
        self.assertEqual((lo, hi), (0, 1))
        self.assertEqual(merged.surface, "私学生")

        # 히스토리 상한(3) 및 이전/다음 탐색
        for i in range(4):
            ctrl.apply_result(f"文{i}", [m1], translation=f"번역{i}")
        self.assertEqual(len(ctrl.history), 3)
        self.assertEqual([h["text"] for h in ctrl.history], ["文1", "文2", "文3"])
        self.assertEqual(ctrl.get_prev_history()["text"], "文2")  # type: ignore[index]
        self.assertEqual(ctrl.get_next_history()["text"], "文3")  # type: ignore[index]

    def test_hdr_tonemap_auto_and_off(self) -> None:
        bright = Image.new("RGB", (16, 16), (255, 255, 255))
        off_img = tonemap_hdr_image(bright, mode="off")
        auto_img = tonemap_hdr_image(bright, mode="auto")
        self.assertEqual(off_img.getpixel((0, 0)), (255, 255, 255))
        self.assertLess(auto_img.getpixel((0, 0))[0], 255)

        sdr = Image.new("RGB", (16, 16), (120, 130, 140))
        self.assertEqual(tonemap_hdr_image(sdr, mode="auto").getpixel((0, 0)), (120, 130, 140))

    def test_bench_ocr_cer_and_furigana_leak(self) -> None:
        self.assertEqual(normalize_jp_text("ＡＢＣ　123\nテスト"), "ABC123テスト")
        self.assertEqual(compute_cer("今日はいい天気", "今日はいい天気"), 0.0)
        self.assertAlmostEqual(compute_cer("あいうえ", "あいおえ"), 0.25)
        self.assertTrue(detect_furigana_leak("漢字を読む", "漢字(かんじ)を読む"))
        self.assertFalse(detect_furigana_leak("漢字を読む", "漢字を読む"))

    def test_bench_ocr_excludes_errors_from_avg_latency(self) -> None:
        import tempfile
        from pathlib import Path

        from scripts.bench_ocr import benchmark_folder

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "a.png").write_bytes(b"fake")
            (d / "a.txt").write_text("あいう", encoding="utf-8")
            (d / "b.png").write_bytes(b"fake")
            (d / "b.txt").write_text("えお", encoding="utf-8")

            def _flaky(p: Path) -> tuple[str, float]:
                if p.name == "b.png":
                    raise RuntimeError("boom")
                return "あいう", 120.0

            summaries = benchmark_folder(d, {"flaky": _flaky})
            s = summaries["flaky"]
            self.assertEqual(s.count, 2)
            self.assertEqual(s.error_count, 1)
            self.assertAlmostEqual(s.avg_latency_ms, 120.0)


if __name__ == "__main__":
    unittest.main()
