from __future__ import annotations

import asyncio
import base64
import io
import math
import re
import struct
import wave
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

import httpx
import numpy as np
import soxr

from .config import Settings
from .protocol import pcm16_mono_to_wav


class ProviderError(RuntimeError):
    pass


def _endpoint(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def _response_message(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    message = payload.get("message")
    if isinstance(message, str):
        return message[:300]
    error = payload.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"][:300]
    return ""


def _safe_response_message(response: httpx.Response) -> str:
    try:
        return _response_message(response.json())
    except ValueError:
        return ""


def _extract_openai_message(payload: Any) -> str:
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts).strip()
    return ""


def _split_text(text: str, maximum: int) -> list[str]:
    """Split long TTS input at sentence boundaries without dropping text."""
    text = text.strip()
    if not text:
        return []
    if len(text) <= maximum:
        return [text]

    sentences = re.split(r"(?<=[。！？!?；;\n])", text)
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if not sentence:
            continue
        while len(sentence) > maximum:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(sentence[:maximum])
            sentence = sentence[maximum:]
        if len(current) + len(sentence) > maximum:
            if current:
                chunks.append(current)
            current = sentence
        else:
            current += sentence
    if current:
        chunks.append(current)
    return chunks


def wav_to_pcm24k(wav_bytes: bytes) -> bytes:
    """Normalize a PCM WAV response to BOX-3's 24 kHz, 16-bit mono contract."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as source:
            channels = source.getnchannels()
            sample_width = source.getsampwidth()
            sample_rate = source.getframerate()
            compression = source.getcomptype()
            frames = source.readframes(source.getnframes())
    except (EOFError, wave.Error) as exc:
        raise ProviderError("TTS response was not a valid WAV file") from exc

    if compression != "NONE" or sample_width != 2 or channels < 1:
        raise ProviderError(
            "TTS WAV must be uncompressed 16-bit PCM with at least one channel"
        )
    samples = np.frombuffer(frames, dtype="<i2")
    if channels > 1:
        usable = len(samples) - (len(samples) % channels)
        samples = (
            samples[:usable]
            .reshape(-1, channels)
            .astype(np.float32)
            .mean(axis=1)
        )
    else:
        samples = samples.astype(np.float32)
    if sample_rate != 24000:
        samples = soxr.resample(samples, sample_rate, 24000, quality="HQ")
    normalized = np.clip(np.rint(samples), -32768, 32767).astype("<i2")
    return normalized.tobytes()


class VoiceProviders:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.settings = settings
        self._transport = transport

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self._transport)

    async def transcribe(self, pcm16k: bytes) -> str:
        if self.settings.mock_mode:
            await asyncio.sleep(0.05)
            return "测试 NAS Agent 是否连接成功"
        if self.settings.asr_provider == "aliyun_model_studio":
            return await self._transcribe_aliyun(pcm16k)
        return await self._transcribe_openai(pcm16k)

    async def _transcribe_openai(self, pcm16k: bytes) -> str:
        wav = pcm16_mono_to_wav(pcm16k)
        headers = {"Authorization": f"Bearer {self.settings.effective_asr_api_key}"}
        data = {"model": self.settings.asr_model}
        if self.settings.asr_language:
            data["language"] = self.settings.asr_language
        files = {"file": ("audio.wav", wav, "audio/wav")}
        try:
            async with self._client(self.settings.asr_timeout_seconds) as client:
                response = await client.post(
                    _endpoint(self.settings.asr_base_url, "audio/transcriptions"),
                    headers=headers,
                    data=data,
                    files=files,
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"ASR request failed: {exc}") from exc
        text = payload.get("text") if isinstance(payload, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("ASR response did not contain non-empty text")
        return text.strip()

    async def _transcribe_aliyun(self, pcm16k: bytes) -> str:
        wav = pcm16_mono_to_wav(pcm16k)
        audio_data_url = (
            "data:audio/wav;base64," + base64.b64encode(wav).decode("ascii")
        )
        payload: dict[str, Any] = {
            "model": self.settings.asr_model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {"data": audio_data_url},
                        }
                    ],
                }
            ],
            "stream": False,
            "asr_options": {
                "enable_itn": self.settings.asr_enable_itn,
            },
        }
        if self.settings.asr_language:
            payload["asr_options"]["language"] = self.settings.asr_language
        headers = {
            "Authorization": f"Bearer {self.settings.effective_asr_api_key}",
            "Content-Type": "application/json",
        }
        try:
            async with self._client(self.settings.asr_timeout_seconds) as client:
                response = await client.post(
                    _endpoint(self.settings.asr_base_url, "chat/completions"),
                    headers=headers,
                    json=payload,
                )
                response.raise_for_status()
                body = response.json()
        except httpx.HTTPStatusError as exc:
            detail = _safe_response_message(exc.response)
            suffix = f": {detail}" if detail else ""
            raise ProviderError(
                f"Aliyun ASR returned HTTP {exc.response.status_code}{suffix}"
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(
                f"Aliyun ASR request failed: {type(exc).__name__}"
            ) from exc
        text = _extract_openai_message(body)
        if not text:
            raise ProviderError("Aliyun ASR response did not contain transcription")
        return text

    async def mock_answer(self) -> str:
        await asyncio.sleep(0.05)
        return "NAS Agent 已连接成功，可以开始配置模型和 MCP 了。"

    async def synthesize(
        self,
        text: str,
        *,
        voice: str | None = None,
    ) -> AsyncIterator[bytes]:
        # Snapshot the voice once per answer. An admin change becomes visible
        # on the next TTS request without switching voices midway through a
        # multi-piece response.
        selected_voice = voice or self.settings.tts_voice
        if self.settings.mock_mode:
            # A short audible two-tone signal verifies the complete WSS/audio path.
            sample_rate = 24000
            for frequency in (523.25, 659.25):
                frames = bytearray()
                for index in range(int(sample_rate * 0.22)):
                    envelope = min(
                        1.0,
                        index / 300,
                        (sample_rate * 0.22 - index) / 300,
                    )
                    value = int(
                        7000
                        * envelope
                        * math.sin(2 * math.pi * frequency * index / sample_rate)
                    )
                    frames.extend(struct.pack("<h", value))
                yield bytes(frames)
                await asyncio.sleep(0.02)
            return

        if self.settings.tts_provider == "aliyun_model_studio":
            async for chunk in self._synthesize_aliyun(text, selected_voice):
                yield chunk
            return
        async for chunk in self._synthesize_openai(text, selected_voice):
            yield chunk

    async def _synthesize_openai(
        self,
        text: str,
        voice: str,
    ) -> AsyncIterator[bytes]:
        payload = {
            "model": self.settings.tts_model,
            "voice": voice,
            "input": text,
            "response_format": self.settings.tts_response_format,
        }
        headers = {
            "Authorization": f"Bearer {self.settings.effective_tts_api_key}",
            "Content-Type": "application/json",
        }
        try:
            async with self._client(self.settings.tts_timeout_seconds) as client:
                async with client.stream(
                    "POST",
                    _endpoint(self.settings.tts_base_url, "audio/speech"),
                    headers=headers,
                    json=payload,
                ) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes(
                        self.settings.tts_chunk_bytes
                    ):
                        if chunk:
                            yield chunk
        except httpx.HTTPError as exc:
            raise ProviderError(f"TTS request failed: {exc}") from exc

    async def _synthesize_aliyun(
        self,
        text: str,
        voice: str,
    ) -> AsyncIterator[bytes]:
        pieces = _split_text(text, self.settings.tts_max_chars_per_request)
        if not pieces:
            raise ProviderError("Cannot synthesize an empty response")
        for piece in pieces:
            pcm = await self._synthesize_aliyun_piece(piece, voice)
            step = self.settings.tts_chunk_bytes & ~1
            for offset in range(0, len(pcm), step):
                yield pcm[offset : offset + step]

    async def _synthesize_aliyun_piece(self, text: str, voice: str) -> bytes:
        payload = {
            "model": self.settings.tts_model,
            "input": {
                "text": text,
                "voice": voice,
                "language_type": self.settings.tts_language_type,
            },
        }
        headers = {
            "Authorization": f"Bearer {self.settings.effective_tts_api_key}",
            "Content-Type": "application/json",
        }
        try:
            async with self._client(self.settings.tts_timeout_seconds) as client:
                response = await client.post(
                    _endpoint(
                        self.settings.tts_base_url,
                        "services/aigc/multimodal-generation/generation",
                    ),
                    headers=headers,
                    json=payload,
                )
                response.raise_for_status()
                body = response.json()
                audio = body["output"]["audio"]
                audio_url = audio.get("url")
                audio_data = audio.get("data")
                if audio_url:
                    wav_bytes = await self._download_tts_audio(client, audio_url)
                elif audio_data:
                    wav_bytes = base64.b64decode(audio_data, validate=True)
                else:
                    raise ProviderError(
                        "Aliyun TTS response did not contain audio URL or data"
                    )
        except ProviderError:
            raise
        except httpx.HTTPStatusError as exc:
            detail = _safe_response_message(exc.response)
            suffix = f": {detail}" if detail else ""
            raise ProviderError(
                f"Aliyun TTS returned HTTP {exc.response.status_code}{suffix}"
            ) from exc
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise ProviderError(
                f"Aliyun TTS request failed: {type(exc).__name__}"
            ) from exc
        return wav_to_pcm24k(wav_bytes)

    async def _download_tts_audio(
        self,
        client: httpx.AsyncClient,
        audio_url: str,
    ) -> bytes:
        parsed = urlsplit(audio_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ProviderError("Aliyun TTS returned an invalid audio URL")
        downloaded = bytearray()
        try:
            async with client.stream("GET", audio_url) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    downloaded.extend(chunk)
                    if len(downloaded) > self.settings.tts_max_download_bytes:
                        raise ProviderError(
                            "Aliyun TTS audio exceeded TTS_MAX_DOWNLOAD_BYTES"
                        )
        except httpx.HTTPError as exc:
            # Do not include the signed temporary URL in diagnostics.
            raise ProviderError(
                f"Aliyun TTS audio download failed: {type(exc).__name__}"
            ) from exc
        if not downloaded:
            raise ProviderError("Aliyun TTS downloaded an empty audio file")
        return bytes(downloaded)
