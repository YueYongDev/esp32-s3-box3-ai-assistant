from __future__ import annotations

import asyncio
import hmac
import logging
import sys
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from loguru import logger as pipecat_logger

from .agent_catalog import AgentCatalog
from .admin import create_admin_router
from .config import Settings, get_settings
from .diagnostics import DiagnosticsStore
from .mijia_auth import MijiaAuthManager
from .pipecat_runtime import PipecatRuntime
from .pi_rpc_runtime import MockTextAgent, PiRpcRuntime
from .protocol import (
    ProtocolError,
    RealtimeSession,
    decode_audio_delta,
    decode_event,
    encode_audio_delta,
)
from .providers import ProviderError, VoiceProviders
from .runtime_config import RuntimePreferences


logger = logging.getLogger("box3-nas-agent")


class Runtime:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.preferences = RuntimePreferences(settings.data_dir)
        self.preferences.apply(settings)
        self.catalog = AgentCatalog(
            settings.data_dir,
            settings.skills_dir,
            settings.mcp_servers_json,
        )
        self.providers = VoiceProviders(settings)
        self.mijia_auth = MijiaAuthManager(
            settings.data_dir / "mijia" / "auth.json"
        )
        self.diagnostics = DiagnosticsStore(
            settings.data_dir,
            settings.diagnostics_retention_days,
        )
        self.text_agent = (
            MockTextAgent()
            if settings.mock_mode
            else PiRpcRuntime(settings, self.catalog, self.diagnostics)
        )
        self.pipecat = PipecatRuntime(
            settings,
            self.providers,
            self.diagnostics,
            self.text_agent,
        )


runtime: Runtime | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global runtime
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    pipecat_logger.remove()
    pipecat_logger.add(sys.stderr, level=settings.log_level.upper())
    runtime = Runtime(settings)
    catalog = runtime.catalog.list_mcp_servers()
    logger.info(
        "Gateway ready: mock=%s engine=%s skills=%d mcp_servers=%d",
        settings.mock_mode,
        runtime.text_agent.engine,
        len(runtime.catalog.list_skills()),
        len(catalog["mcpServers"]),
    )
    yield
    await runtime.text_agent.close()
    runtime.diagnostics.close()


app = FastAPI(title="BOX-3 NAS Agent", version="0.2.0", lifespan=lifespan)
started_monotonic = time.monotonic()


def _runtime() -> Runtime:
    assert runtime is not None
    return runtime


app.include_router(create_admin_router(_runtime, started_monotonic))


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    assert runtime is not None
    return {
        "status": "ok",
        "mock_mode": runtime.settings.mock_mode,
        "agent_engine": runtime.text_agent.engine,
        "agent_version": runtime.text_agent.engine_version,
        "skills": [
            item["name"]
            for item in runtime.catalog.list_skills()
            if item["enabled"]
        ],
        "mcp_servers": sorted(
            name
            for name, config in runtime.catalog.list_mcp_servers()[
                "mcpServers"
            ].items()
            if not config.get("disabled")
        ),
    }


def _authorized(websocket: WebSocket, settings: Settings) -> bool:
    if settings.allow_unauthenticated_lan and not settings.device_token:
        return True
    supplied = websocket.headers.get("authorization", "")
    expected = f"Bearer {settings.device_token}"
    return bool(settings.device_token) and hmac.compare_digest(supplied, expected)


async def _send(websocket: WebSocket, event_type: str, **payload: Any) -> None:
    await websocket.send_json({"type": event_type, **payload})


async def _run_response(
    websocket: WebSocket,
    session: RealtimeSession,
    pcm: bytes,
) -> None:
    assert runtime is not None
    started = time.perf_counter()
    try:
        instructions = str(session.client_session.get("instructions") or "")
        pcm_carry = b""
        audio_stream_started = 0.0
        audio_stream_bytes = 0

        async def on_transcript(transcript: str) -> None:
            await _send(
                websocket,
                "conversation.item.input_audio_transcription.completed",
                transcript=transcript,
            )
            await _send(
                websocket,
                "response.created",
                response={"status": "in_progress"},
            )

        async def on_audio(chunk: bytes) -> None:
            nonlocal pcm_carry, audio_stream_started, audio_stream_bytes
            pcm_carry += chunk
            aligned_length = len(pcm_carry) & ~1
            if aligned_length:
                if not audio_stream_started:
                    audio_stream_started = time.monotonic()
                await _send(
                    websocket,
                    "response.audio.delta",
                    delta=encode_audio_delta(pcm_carry[:aligned_length]),
                )
                audio_stream_bytes += aligned_length
                pcm_carry = pcm_carry[aligned_length:]
                # PCM24k mono 16-bit consumes 48,000 bytes/s. Pace delivery at
                # the physical playback rate so a long answer never has to fit
                # entirely in ESP32 PSRAM and the WebSocket receive callback
                # remains responsive to ping/control frames.
                target_elapsed = audio_stream_bytes / 48000
                remaining = target_elapsed - (
                    time.monotonic() - audio_stream_started
                )
                if remaining > 0:
                    await asyncio.sleep(remaining)

        async def on_answer(answer: str) -> None:
            await _send(
                websocket,
                "response.audio_transcript.delta",
                delta=answer,
                replace=True,
            )

        result = await runtime.pipecat.run(
            pcm,
            session.conversation,
            instructions,
            session.id,
            on_transcript,
            on_answer,
            on_audio,
        )
        if pcm_carry:
            await _send(
                websocket,
                "response.audio.delta",
                delta=encode_audio_delta(pcm_carry + b"\x00"),
            )
        transcript = result.transcript
        answer = result.answer
        await _send(websocket, "response.audio_transcript.done", transcript=answer)
        await _send(
            websocket,
            "response.done",
            response={"status": "completed", "usage": {"plugins": {}}},
        )
        session.conversation.extend(
            [
                {"role": "user", "content": transcript},
                {"role": "assistant", "content": answer},
            ]
        )
        limit = runtime.settings.session_history_messages
        session.conversation[:] = session.conversation[-limit:]
        runtime.diagnostics.record_message(
            session.id,
            "user",
            transcript,
            metadata={
                "input": "voice",
                "audio_bytes": len(pcm),
            },
        )
        runtime.diagnostics.record_message(
            session.id,
            "assistant",
            answer,
            metadata={
                "output": "voice",
                "audio_bytes": result.audio_bytes,
                "stages_ms": result.stage_ms,
            },
        )
        stored_transcript = transcript if runtime.settings.store_transcripts else None
        stored_answer = answer if runtime.settings.store_transcripts else None
        runtime.diagnostics.record_utterance(
            session.id,
            len(pcm),
            int((time.perf_counter() - started) * 1000),
            stored_transcript,
            stored_answer,
        )
    except asyncio.CancelledError:
        logger.info("Response cancelled for session %s", session.id)
        runtime.diagnostics.record_event(
            session.id,
            "warning",
            "response",
            "语音响应已取消",
        )
        raise
    except (ProviderError, ProtocolError, Exception) as exc:
        logger.exception("Response failed for session %s", session.id)
        runtime.diagnostics.record_error(session.id, str(exc))
        try:
            await _send(
                websocket,
                "error",
                error={
                    "code": "nas_agent_error",
                    "message": str(exc),
                    "param": None,
                },
            )
        except Exception:
            pass


async def realtime_socket(websocket: WebSocket) -> None:
    assert runtime is not None
    if not _authorized(websocket, runtime.settings):
        await websocket.close(code=1008, reason="invalid device token")
        return
    await websocket.accept()
    session = RealtimeSession()
    response_task: asyncio.Task[None] | None = None
    client_ip = websocket.client.host if websocket.client else ""
    runtime.diagnostics.start_session(
        session.id,
        client_ip,
        websocket.headers.get("user-agent", ""),
        source="esp",
        display_name=websocket.headers.get("x-device-name", "") or "ESP32-S3-BOX-3",
    )
    logger.info("Device connected, session=%s", session.id)
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            text = message.get("text")
            if text is None:
                continue
            try:
                event = decode_event(text)
                event_type = event["type"]
                if event_type == "session.update":
                    session.client_session = event.get("session") or {}
                    await _send(
                        websocket,
                        "session.updated",
                        session={"id": session.id, **session.client_session},
                    )
                elif event_type == "input_audio_buffer.append":
                    session.append_audio(
                        decode_audio_delta(event.get("audio", "")),
                        runtime.settings.max_audio_bytes,
                    )
                elif event_type == "input_audio_buffer.commit":
                    session.commit_audio()
                    await _send(websocket, "input_audio_buffer.committed")
                elif event_type == "response.create":
                    if response_task and not response_task.done():
                        raise ProtocolError("a response is already in progress")
                    response_task = asyncio.create_task(
                        _run_response(
                            websocket,
                            session,
                            session.take_committed_audio(),
                        )
                    )
                elif event_type == "response.cancel":
                    if response_task and not response_task.done():
                        response_task.cancel()
                        await asyncio.gather(response_task, return_exceptions=True)
                    response_task = None
                elif event_type == "input_audio_buffer.clear":
                    session.audio_buffer.clear()
                    session.committed_audio = None
                else:
                    logger.debug("Ignoring unsupported event type: %s", event_type)
            except ProtocolError as exc:
                await _send(
                    websocket,
                    "error",
                    error={
                        "code": "invalid_request_error",
                        "message": str(exc),
                        "param": None,
                    },
                )
    except WebSocketDisconnect:
        pass
    finally:
        if response_task and not response_task.done():
            response_task.cancel()
            await asyncio.gather(response_task, return_exceptions=True)
        await runtime.text_agent.close_session(session.id)
        runtime.diagnostics.finish_session(session.id)
        logger.info("Device disconnected, session=%s", session.id)


app.websocket("/api-ws/v1/realtime")(realtime_socket)
app.websocket("/v1/realtime")(realtime_socket)
