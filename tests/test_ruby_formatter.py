import unittest

from morph.tokenizer import Morpheme, format_ruby_text


class TestRubyFormatter(unittest.TestCase):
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
