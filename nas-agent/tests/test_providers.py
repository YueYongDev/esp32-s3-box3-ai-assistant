import base64
import json
import struct

import httpx
import pytest

from app.config import Settings
from app.protocol import pcm16_mono_to_wav
from app.providers import VoiceProviders, _split_text, wav_to_pcm24k


def real_settings(**overrides):
    values = {
        "_env_file": None,
        "device_token": "sk-device",
        "mock_mode": False,
        "dashscope_api_key": "sk-dashscope",
        "llm_api_key": "sk-deepseek",
        "asr_provider": "aliyun_model_studio",
        "asr_base_url": "https://dashscope.test/compatible-mode/v1",
        "tts_provider": "aliyun_model_studio",
        "tts_base_url": "https://dashscope.test/api/v1",
        "tts_chunk_bytes": 1000,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.mark.asyncio
async def test_aliyun_asr_uses_chat_completion_with_wav_data_url():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/compatible-mode/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer sk-dashscope"
        payload = json.loads(request.content)
        assert payload["model"] == "qwen3-asr-flash"
        assert payload["asr_options"] == {"enable_itn": True, "language": "zh"}
        data_url = payload["messages"][0]["content"][0]["input_audio"]["data"]
        prefix, encoded = data_url.split(",", 1)
        assert prefix == "data:audio/wav;base64"
        assert base64.b64decode(encoded).startswith(b"RIFF")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": "打开客厅灯"}}
                ]
            },
        )

    providers = VoiceProviders(
        real_settings(),
        transport=httpx.MockTransport(handler),
    )
    assert await providers.transcribe(b"\0\0" * 1600) == "打开客厅灯"


@pytest.mark.asyncio
async def test_aliyun_tts_downloads_wav_and_normalizes_to_pcm24k():
    pcm16k = b"".join(
        struct.pack("<h", 1000 if index % 20 < 10 else -1000)
        for index in range(1600)
    )
    wav16k = pcm16_mono_to_wav(pcm16k, sample_rate=16000)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert (
                request.url.path
                == "/api/v1/services/aigc/multimodal-generation/generation"
            )
            payload = json.loads(request.content)
            assert payload == {
                "model": "qwen3-tts-flash",
                "input": {
                    "text": "已经为你打开客厅灯。",
                    "voice": "Cherry",
                    "language_type": "Chinese",
                },
            }
            return httpx.Response(
                200,
                json={
                    "output": {
                        "audio": {
                            "data": "",
                            "url": "https://audio.test/result.wav?signature=secret",
                        }
                    }
                },
            )
        assert request.url.host == "audio.test"
        return httpx.Response(200, content=wav16k)

    providers = VoiceProviders(
        real_settings(),
        transport=httpx.MockTransport(handler),
    )
    chunks = [
        chunk async for chunk in providers.synthesize("已经为你打开客厅灯。")
    ]
    pcm24k = b"".join(chunks)
    assert len(pcm24k) == 4800
    assert all(len(chunk) <= 1000 for chunk in chunks)
    assert all(len(chunk) % 2 == 0 for chunk in chunks)


@pytest.mark.asyncio
async def test_aliyun_tts_snapshots_voice_for_a_multi_piece_answer():
    requested_voices = []
    settings = real_settings(
        tts_voice="Serena",
        tts_max_chars_per_request=4,
    )
    wav24k = pcm16_mono_to_wav(b"\0\0" * 240, sample_rate=24000)

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requested_voices.append(payload["input"]["voice"])
        settings.tts_voice = "Cherry"
        return httpx.Response(
            200,
            json={
                "output": {
                    "audio": {
                        "data": base64.b64encode(wav24k).decode(),
                        "url": "",
                    }
                }
            },
        )

    providers = VoiceProviders(
        settings,
        transport=httpx.MockTransport(handler),
    )
    chunks = [chunk async for chunk in providers.synthesize("第一段。第二段。")]

    assert chunks
    assert len(requested_voices) > 1
    assert set(requested_voices) == {"Serena"}


def test_wav_normalizer_downmixes_stereo():
    mono = b"".join(struct.pack("<h", index) for index in range(240))
    stereo = b"".join(
        mono[offset : offset + 2] * 2 for offset in range(0, len(mono), 2)
    )
    wav = bytearray(pcm16_mono_to_wav(stereo, sample_rate=24000))
    wav[22:24] = struct.pack("<H", 2)
    wav[28:32] = struct.pack("<I", 24000 * 4)
    wav[32:34] = struct.pack("<H", 4)
    assert wav_to_pcm24k(bytes(wav)) == mono


def test_tts_text_split_preserves_all_text():
    text = "第一句话。第二句话很长很长。第三句话！"
    pieces = _split_text(text, 8)
    assert "".join(pieces) == text
    assert all(0 < len(piece) <= 8 for piece in pieces)
