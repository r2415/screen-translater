import unittest

from morph.tokenizer import Morpheme, format_inline_furigana, format_ruby_text


class TestRubyFormatter(unittest.TestCase):
    def test_fallback_respects_repeated_kanji_positions(self):
        sentence = "生の魚と生物"
        morphs = [Morpheme("生", "生", "なま", "名詞")]
        self.assertIn("生物<rt>せいぶつ</rt>", format_ruby_text(sentence, morphs))
        rendered = format_inline_furigana(sentence, morphs)
        self.assertEqual(rendered.count("(なま)"), 1)
        self.assertIn("(せいぶつ)", rendered)

    def test_non_kana_reading_falls_back(self):
        from morph.tokenizer import backfill_morph_readings, is_valid_reading

        for bad in ("N/A", "taka", "たか1", "ー", "・", "???"):
            with self.subTest(reading=bad):
                morphs = [Morpheme("高台", "高台", bad, "名詞")]
                self.assertIn("(たかだい)", format_inline_furigana("高台", morphs))
                self.assertEqual(backfill_morph_readings("高台", morphs)[0].reading, "たかだい")
        self.assertTrue(is_valid_reading("珈琲", "コーヒー"))
        self.assertTrue(is_valid_reading("続", "つゞく"))

    def test_partial_inflection_keeps_uncovered_kanji(self):
        sentence = "本を読んで行く。"
        morphs = [Morpheme("読んで", "読む", "よんで", "動詞")]
        rendered = format_ruby_text(sentence, morphs)
        self.assertIn("読んで<rt>よんで</rt>", rendered)
        self.assertIn("行く<rt>いく</rt>", rendered)
        self.assertIn("(いく)", format_inline_furigana(sentence, morphs))

    def test_adds_ruby_to_kanji_words_only(self):
        sentence = "君が好きだったんだ。"
        morphs = [
            Morpheme(surface="君", lemma="君", reading="きみ", pos="名詞"),
            Morpheme(surface="が", lemma="が", reading="が", pos="助詞"),
            Morpheme(surface="好きだった", lemma="好きだ", reading="すきだった", pos="形容動詞"),
            Morpheme(surface="ん", lemma="の", reading="ん", pos="助詞"),
            Morpheme(surface="だ", lemma="だ", reading="だ", pos="助動詞"),
            Morpheme(surface="。", lemma="。", reading="*", pos="補助記号"),
        ]
        html_out = format_ruby_text(sentence, morphs)
        # Kanji words get ruby tag
        self.assertIn("<ruby>君<rt>きみ</rt></ruby>", html_out)
        self.assertIn("<ruby>好きだった<rt>すきだった</rt></ruby>", html_out)
        # Particles/punctuation without kanji remain plain text
        self.assertNotIn("<ruby>が", html_out)
        self.assertIn("が", html_out)
        self.assertIn("。", html_out)

    def test_handles_empty_or_no_reading(self):
        sentence = "あいうえお"
        morphs = [Morpheme(surface="あいうえお", lemma="あいうえお", reading="あいうえお", pos="感動詞")]
        html_out = format_ruby_text(sentence, morphs)
        self.assertEqual(html_out, "あいうえお")

    def test_escapes_html_characters(self):
        sentence = "<君 & 僕>"
        morphs = [
            Morpheme(surface="君", lemma="君", reading="きみ", pos="名詞"),
            Morpheme(surface="僕", lemma="僕", reading="ぼく", pos="名詞"),
        ]
        html_out = format_ruby_text(sentence, morphs)
        self.assertIn("&lt;", html_out)
        self.assertIn("&amp;", html_out)
        self.assertIn("&gt;", html_out)
        self.assertIn("<ruby>君<rt>きみ</rt></ruby>", html_out)
        self.assertIn("<ruby>僕<rt>ぼく</rt></ruby>", html_out)

if __name__ == "__main__":
    unittest.main()
