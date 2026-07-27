from __future__ import annotations

import base64
import io
import json
import struct
import uuid
from dataclasses import dataclass, field
from typing import Any


class ProtocolError(ValueError):
    pass


def encode_event(event_type: str, **payload: Any) -> str:
    return json.dumps({"type": event_type, **payload}, ensure_ascii=False)


def decode_event(text: str) -> dict[str, Any]:
    try:
        event = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProtocolError("invalid JSON event") from exc
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise ProtocolError("event must contain a string type")
    return event


def decode_audio_delta(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, TypeError) as exc:
        raise ProtocolError("invalid base64 audio") from exc


def encode_audio_delta(pcm: bytes) -> str:
    return base64.b64encode(pcm).decode("ascii")


def pcm16_mono_to_wav(pcm: bytes, sample_rate: int = 16000) -> bytes:
    if len(pcm) % 2:
        pcm = pcm[:-1]
    out = io.BytesIO()
    out.write(b"RIFF")
    out.write(struct.pack("<I", 36 + len(pcm)))
    out.write(b"WAVEfmt ")
    out.write(struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16))
    out.write(b"data")
    out.write(struct.pack("<I", len(pcm)))
    out.write(pcm)
    return out.getvalue()


@dataclass
class RealtimeSession:
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    audio_buffer: bytearray = field(default_factory=bytearray)
    committed_audio: bytes | None = None
    client_session: dict[str, Any] = field(default_factory=dict)
    conversation: list[dict[str, Any]] = field(default_factory=list)

    def append_audio(self, pcm: bytes, maximum: int) -> None:
        if len(self.audio_buffer) + len(pcm) > maximum:
            raise ProtocolError("audio buffer exceeds configured limit")
        self.audio_buffer.extend(pcm)

    def commit_audio(self) -> int:
        if not self.audio_buffer:
            raise ProtocolError("cannot commit an empty audio buffer")
        self.committed_audio = bytes(self.audio_buffer)
        self.audio_buffer.clear()
        return len(self.committed_audio)

    def take_committed_audio(self) -> bytes:
        if self.committed_audio is None:
            raise ProtocolError("response.create received before audio commit")
        pcm = self.committed_audio
        self.committed_audio = None
        return pcm
