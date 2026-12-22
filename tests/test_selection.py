import os
from unittest.mock import patch

import pytest

from llm import backend
from ocr import vision


@pytest.mark.parametrize("address", ["", "///", "http://localhost:8080/v1"])
@pytest.mark.parametrize("model", ["", "gpt-6-luna"])
def test_invalid_endpoint_disables_both_factories(address, model):
    with patch.dict(os.environ, {"OPENAI_BASE_URL": address, "OPENAI_API_KEY": "local",
                                 "PAID_LLM_MODEL": model}, clear=True):
        assert (backend.build_explainer(), vision.build_vision_ocr()) == (None, None)


@pytest.mark.parametrize("legacy", [
    {"OPENAI_MODEL": "gpt-5.4-mini", "OPENAI_API_KEY": "old"},
    {"GEMINI_API_KEY": "old", "OPENAI_BASE_URL": "http://localhost:8080/v1"},
    {"GEMINI_API_KEY": "old", "OPENAI_API_KEY": "old"},
    {"LLM_BACKEND": "auto", "OPENAI_API_KEY": "old"},
])
def test_legacy_needs_explicit_selection(legacy):
    with patch.dict(os.environ, legacy, clear=True):
        assert (backend.build_explainer(), vision.build_vision_ocr()) == (None, None)


@pytest.mark.parametrize("model,key", [
    ("", "OPENAI_API_KEY"),
    (" GPT-6-LUNA ", "OPENAI_API_KEY"),
    ("claude-haiku-5-5", "ANTHROPIC_API_KEY"),
])
def test_selected_key_only(model, key):
    from config import select_model

    keys = {"OPENAI_API_KEY": "secret-a", "ANTHROPIC_API_KEY": "secret-b"}
    with patch.dict(os.environ, {"PAID_LLM_MODEL": model, **keys}, clear=True):
        selected = select_model()
        assert selected.key == keys[key]
        assert "secret-" not in repr(selected)
        os.environ[key] = " "
        assert backend.build_explainer() is None
        assert vision.build_vision_ocr() is None
        assert backend.build_explainer(selected)._api_key == keys[key]
        assert vision.build_vision_ocr(selected)._api_key == keys[key]


@pytest.mark.parametrize("model", ["gemini-helium", "bad-model"])
def test_unknown_model_never_defaults_to_luna(model):
    with patch.dict(os.environ, {"PAID_LLM_MODEL": model, "OPENAI_API_KEY": "k"}, clear=True):
        assert backend.build_explainer() is None
        assert vision.build_vision_ocr() is None


@pytest.mark.parametrize("model,name", [
    ("gpt-6-luna", "OPENAI_API_KEY"),
    ("claude-haiku-5-5", "ANTHROPIC_API_KEY"),
])
@pytest.mark.parametrize("separator", ["\n", "\r\n", "\t", " ", "\x7f", "한"])
def test_invalid_key_never_reaches_http(model, name, separator):
    from config import select_model

    env = {"PAID_LLM_MODEL": model, name: f"private-left{separator}private-right"}
    with patch.dict(os.environ, env, clear=True):
        selected = select_model()
        assert selected.status == "설정 오류"
        assert not selected.key
        assert name in selected.summary
        assert "private-" not in selected.summary
        assert backend.build_explainer(selected) is None
        assert vision.build_vision_ocr(selected) is None


def test_model_caches_do_not_share_text_or_similar_images(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    for model, expected in (("gpt-6-luna", None), ("claude-haiku-5-5", None), ("gpt-6-luna", "Luna")):
        with patch.dict(os.environ, {"PAID_LLM_MODEL": model}, clear=True):
            path = config.select_model().cache_path
        assert path.name == f"llm_cache_{model}.db"
        cache = backend.PersistentLLMCache(path)
        try:
            assert cache.get_text("same") == expected
            for key in ("same", "near"):
                scene = cache.get_scene(key, dhash=17)
                assert (scene.translation if scene else None) == expected
            label = "Luna" if model == "gpt-6-luna" else "Haiku"
            cache.put_text("same", label)
            cache.put_scene("same", 17, backend.SceneAnalysis(sentence="猫", translation=label))
        finally:
            cache.close()


def test_legacy_config_defers_local_ocr_and_retries_failed_load():
    from config import select_model
    from ocr import build_ocr

    with patch.dict(os.environ, {"OPENAI_MODEL": "old", "OPENAI_API_KEY": "old-key"}, clear=True):
        selection = select_model()
    assert selection.status == "설정 오류"
    with patch("ocr.manga.MangaOcrEngine") as load:
        local = load.return_value
        local.ocr.return_value = "猫"
        load.side_effect = [OSError("offline"), local]
        engine = build_ocr(verbose=False, selection=selection)
        load.assert_not_called()
        assert engine.ocr("image", is_cancelled=lambda: True) == ""
        load.assert_not_called()
        with patch.object(engine, "_clock", return_value=0) as clock:
            assert engine.ocr("image") == ""
            assert engine.ocr("image") == ""
            load.assert_called_once()
            clock.return_value = 61
            assert engine.ocr("image") == "猫"
            assert engine.ocr("image") == "猫"
            assert load.call_count == 2


def test_explicit_model_ignores_old_keys_and_warns():
    from config import select_model

    with patch.dict(os.environ, {
        "PAID_LLM_MODEL": "gpt-6-luna", "GEMINI_API_KEY": "old-secret",
        "OPENAI_FALLBACK_API_KEY": "other-secret", "OPENAI_BASE_URL": "https://api.openai.com/v1/",
    }, clear=True):
        assert not select_model().key
        os.environ["OPENAI_API_KEY"] = "official-secret"
        selected = select_model()
        assert selected.key == "official-secret"
        assert "과금" in selected.summary
        assert "secret" not in selected.summary
