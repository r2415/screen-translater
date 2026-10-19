import unittest
from llm.backend import parse_scene_json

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
        self.assertNotIn("が", surfaces)
        self.assertIn("君", surfaces)
        self.assertIn("好きだった", surfaces)

if __name__ == "__main__":
    unittest.main()
