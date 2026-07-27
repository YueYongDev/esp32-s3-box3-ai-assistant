import json
import stat

import pytest

from app.config import Settings
from app.runtime_config import (
    QWEN3_TTS_FLASH_VOICE_BY_ID,
    QWEN3_TTS_FLASH_VOICES,
    RuntimePreferences,
)


def mock_settings(tmp_path, **overrides):
    values = {
        "_env_file": None,
        "device_token": "sk-device",
        "mock_mode": True,
        "data_dir": tmp_path,
        "tts_voice": "Cherry",
    }
    values.update(overrides)
    return Settings(**values)


def test_voice_catalog_has_unique_api_ids():
    voice_ids = [voice.id for voice in QWEN3_TTS_FLASH_VOICES]
    assert len(voice_ids) == len(set(voice_ids))
    assert set(voice_ids) == set(QWEN3_TTS_FLASH_VOICE_BY_ID)
    assert {"Cherry", "Serena", "Rocky", "Kiki"} <= set(voice_ids)


def test_runtime_voice_is_persisted_and_applied(tmp_path):
    preferences = RuntimePreferences(tmp_path)
    preferences.save_tts_voice("Serena")

    payload = json.loads(preferences.path.read_text(encoding="utf-8"))
    assert payload == {"tts_voice": "Serena"}
    assert stat.S_IMODE(preferences.path.stat().st_mode) == 0o600

    settings = mock_settings(tmp_path)
    preferences.apply(settings)
    assert settings.tts_voice == "Serena"


def test_invalid_runtime_voice_does_not_replace_saved_value(tmp_path):
    preferences = RuntimePreferences(tmp_path)
    preferences.save_tts_voice("Cherry")

    with pytest.raises(ValueError, match="不支持"):
        preferences.save_tts_voice("not-a-real-voice")

    assert json.loads(preferences.path.read_text(encoding="utf-8")) == {
        "tts_voice": "Cherry"
    }


def test_model_config_persists_secrets_and_applies_at_runtime(tmp_path):
    preferences = RuntimePreferences(tmp_path)
    settings = mock_settings(
        tmp_path,
        mock_mode=False,
        asr_api_key="old-asr",
        llm_api_key="old-llm",
        tts_api_key="old-tts",
    )

    public = preferences.save_model_config(
        settings,
        {
            "asr_provider": "aliyun_model_studio",
            "asr_base_url": "https://asr.example.test/v1/",
            "asr_api_key": "new-asr-secret",
            "asr_model": "asr-new",
            "asr_language": "zh",
            "asr_enable_itn": False,
            "llm_base_url": "https://llm.example.test/v1/",
            "llm_api_key": "new-llm-secret",
            "llm_model": "llm-new",
            "tts_provider": "openai_compatible",
            "tts_base_url": "https://tts.example.test/v1/",
            "tts_api_key": "new-tts-secret",
            "tts_model": "tts-new",
            "tts_language_type": "Chinese",
            "tts_response_format": "pcm",
        },
    )

    assert settings.asr_model == "asr-new"
    assert settings.llm_model == "llm-new"
    assert settings.tts_model == "tts-new"
    assert settings.asr_api_key == "new-asr-secret"
    assert stat.S_IMODE(preferences.path.stat().st_mode) == 0o600
    assert "api_key" not in public["asr"]
    assert "api_key" not in public["llm"]
    assert "api_key" not in public["tts"]
    assert public["asr"]["api_key_configured"] is True

    restored = mock_settings(tmp_path)
    preferences.apply(restored)
    assert restored.asr_api_key == "new-asr-secret"
    assert restored.llm_api_key == "new-llm-secret"
    assert restored.tts_api_key == "new-tts-secret"
    assert restored.asr_base_url == "https://asr.example.test/v1"


def test_blank_model_keys_keep_existing_secrets(tmp_path):
    preferences = RuntimePreferences(tmp_path)
    settings = mock_settings(
        tmp_path,
        mock_mode=False,
        asr_api_key="asr-secret",
        llm_api_key="llm-secret",
        tts_api_key="tts-secret",
    )

    preferences.save_model_config(
        settings,
        {
            "asr_api_key": " ",
            "llm_api_key": "",
            "tts_api_key": None,
        },
    )

    payload = json.loads(preferences.path.read_text(encoding="utf-8"))
    assert payload["asr_api_key"] == "asr-secret"
    assert payload["llm_api_key"] == "llm-secret"
    assert payload["tts_api_key"] == "tts-secret"


def test_non_mock_settings_can_start_before_admin_keys_are_configured(tmp_path):
    settings = Settings(
        _env_file=None,
        device_token="sk-device",
        mock_mode=False,
        data_dir=tmp_path,
    )

    assert settings.mock_mode is False
    assert settings.effective_asr_api_key == ""
