import base64

import pytest

from app.protocol import (
    ProtocolError,
    RealtimeSession,
    decode_audio_delta,
    decode_event,
    pcm16_mono_to_wav,
)


def test_audio_round_trip_and_wav_header():
    pcm = b"\x01\x02" * 100
    encoded = base64.b64encode(pcm).decode()
    assert decode_audio_delta(encoded) == pcm
    wav = pcm16_mono_to_wav(pcm)
    assert wav[:4] == b"RIFF"
    assert wav[8:12] == b"WAVE"
    assert wav[44:] == pcm


def test_realtime_session_commit_flow():
    session = RealtimeSession()
    session.append_audio(b"\x00\x00" * 10, maximum=100)
    assert session.commit_audio() == 20
    assert session.take_committed_audio() == b"\x00\x00" * 10
    with pytest.raises(ProtocolError):
        session.take_committed_audio()


def test_protocol_rejects_invalid_events_and_audio():
    with pytest.raises(ProtocolError):
        decode_event('{"missing":"type"}')
    with pytest.raises(ProtocolError):
        decode_audio_delta("not base64!")
