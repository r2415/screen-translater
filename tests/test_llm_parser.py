import unittest
from llm.backend import parse_scene_json, _extract_json_dict


class TestSceneJsonParser(unittest.TestCase):
    def test_excludes_single_char_particles_and_parses_without_m(self):
        raw_json = '''{
            "sentence": "君のことが好きだったんだ。",
            "translation": "너를 좋아했었어.",
            "words": [
                {"s": "君", "l": "君", "r": "きみ", "p": "名詞"},
                {"s": "の", "l": "の", "r": "の", "p": "助詞"},
                {"s": "こと", "l": "こと", "r": "こと", "p": "名詞"},
                {"s": "が", "l": "が", "r": "が", "p": "助詞"},
                {"s": "好きだった", "l": "好きだ", "r": "すきだった", "p": "形容動詞"}
            ]
        }'''
        scene = parse_scene_json(raw_json)
        self.assertEqual(scene.sentence, "君のことが好きだったんだ。")
        self.assertEqual(scene.translation, "너를 좋아했었어.")
        surfaces = [m.surface for m in scene.morphs]
        self.assertNotIn("の", surfaces)
        self.assertNotIn("가", surfaces)
        self.assertIn("君", surfaces)
        self.assertIn("好きだった", surfaces)

    def test_recovers_from_trailing_commas_and_comments(self):
        raw_with_syntax_errors = '''```json
        {
            // Japanese sentence comment
            "sentence": "大丈夫だよ。",
            /* translation notes */
            "translation": "괜찮아.",
            "words": [
                {"s": "大丈夫", "l": "大丈夫", "r": "だいじょうぶ", "p": "形容動詞",},
            ],
        }
        ```'''
        scene = parse_scene_json(raw_with_syntax_errors)
        self.assertEqual(scene.sentence, "大丈夫だよ。")
        self.assertEqual(scene.translation, "괜찮아.")
        self.assertEqual(len(scene.morphs), 1)
        self.assertEqual(scene.morphs[0].surface, "大丈夫")

    def test_extract_json_with_noisy_surrounding_text(self):
        noisy_output = (
            "Here is the parsed sentence from the visual scene:\n"
            '{"sentence": "おはよう", "translation": "좋은 아침", "words": []}\n'
            "Hope this helps with your Japanese study!"
        )
        scene = parse_scene_json(noisy_output)
        self.assertEqual(scene.sentence, "おはよう")
        self.assertEqual(scene.translation, "좋은 아침")

    def test_escaped_newlines_are_unescaped(self):
        escaped_json = '{"sentence": "ライン1\\\\nライン2", "translation": "줄1\\\\n줄2", "words": []}'
        scene = parse_scene_json(escaped_json)
        self.assertEqual(scene.sentence, "ライン1\nライン2")
        self.assertEqual(scene.translation, "줄1\n줄2")

    def test_malformed_json_falls_back_safely(self):
        malformed = "Totally not a json output at all."
        scene = parse_scene_json(malformed, fallback_sentence="원문 폴백")
        self.assertEqual(scene.sentence, "원문 폴백")
        self.assertEqual(scene.translation, malformed)
        self.assertEqual(scene.morphs, [])


if __name__ == "__main__":
    unittest.main()
