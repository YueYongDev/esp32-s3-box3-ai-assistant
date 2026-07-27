from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib.metadata import version
from typing import Any

from pipecat.frames.frames import (
    EndFrame,
    ErrorFrame,
    Frame,
    FunctionCallsStartedFrame,
    FunctionCallInProgressFrame,
    FunctionCallResultFrame,
    InputAudioRawFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import STTSettings
from pipecat.services.stt_service import STTService

from .config import Settings
from .diagnostics import DiagnosticsStore
from .providers import VoiceProviders
from .pi_rpc_runtime import TextAgent


AudioCallback = Callable[[bytes], Awaitable[None]]
TranscriptCallback = Callable[[str], Awaitable[None]]
AnswerCallback = Callable[[str], Awaitable[None]]


@dataclass
class SpeechSegment:
    text: str
    audio_task: asyncio.Task[list[bytes]]
    done: asyncio.Future[None]


@dataclass
class PipelineResult:
    transcript: str = ""
    answer: str = ""
    audio_bytes: int = 0
    stage_ms: dict[str, int] = field(default_factory=dict)


@dataclass
class ToolCallTracker:
    """Track tool calls independently of Pipecat frame routing.

    Function-call lifecycle frames are broadcast by the LLM service and are
    not guaranteed to traverse every downstream processor. The LLM lifecycle
    event and the registered handler share this tracker, so response completion
    cannot race ahead of a pending tool.
    """

    active_ids: set[str] = field(default_factory=set)
    followup_required: bool = False
    feedback_queued: bool = False

    def started(self, tool_call_ids) -> None:
        ids = {str(tool_call_id) for tool_call_id in tool_call_ids}
        if ids:
            self.active_ids.update(ids)
            self.followup_required = True

    def finished(self, tool_call_id: str) -> None:
        self.active_ids.discard(str(tool_call_id))

    def response_started(self) -> None:
        # A response that starts after all tools finished is the follow-up LLM
        # turn generated from their results. Its response-end may complete the
        # pipeline unless it launches another tool.
        if self.followup_required and not self.active_ids:
            self.followup_required = False

    @property
    def blocks_completion(self) -> bool:
        return bool(self.active_ids) or self.followup_required


class ProviderSTTService(STTService):
    """Pipecat STT service backed by the configured batch transcription endpoint."""

    def __init__(self, providers: VoiceProviders, result: PipelineResult):
        super().__init__(
            audio_passthrough=False,
            sample_rate=16000,
            ttfs_p99_latency=1.0,
            settings=STTSettings(
                model=providers.settings.asr_model,
                language=providers.settings.asr_language,
            ),
        )
        self._providers = providers
        self._result = result

    async def run_stt(self, audio: bytes):
        started = time.perf_counter()
        text = await self._providers.transcribe(audio)
        self._result.stage_ms["stt"] = int((time.perf_counter() - started) * 1000)
        yield TranscriptionFrame(
            text=text,
            user_id="box3",
            timestamp=datetime.now(timezone.utc).isoformat(),
            finalized=True,
        )


class ProviderTTSProcessor(FrameProcessor):
    """Streams complete LLM sentences into TTS while generation continues."""

    def __init__(
        self,
        providers: VoiceProviders,
        result: PipelineResult,
        on_answer: AnswerCallback,
        tool_calls: ToolCallTracker,
    ):
        super().__init__()
        self._providers = providers
        self._result = result
        self._on_answer = on_answer
        self._tool_calls = tool_calls
        self._parts: list[str] = []
        self._pending_text = ""
        self._llm_started = 0.0
        self._tts_started = 0.0
        self._speech_queue: asyncio.Queue[SpeechSegment] = asyncio.Queue()
        self._speech_worker: asyncio.Task[None] | None = None
        self._tool_feedback_done: asyncio.Future[None] | None = None
        self._speech_error: Exception | None = None
        self._speech_futures: list[asyncio.Future[None]] = []
        self._audio_tasks: list[asyncio.Task[list[bytes]]] = []

    async def _synthesize_segment(self, text: str) -> list[bytes]:
        return [chunk async for chunk in self._providers.synthesize(text)]

    async def _deliver_speech(self) -> None:
        while True:
            item = await self._speech_queue.get()
            try:
                chunks = await item.audio_task
                for chunk in chunks:
                    await self.push_frame(
                        TTSAudioRawFrame(
                            audio=chunk,
                            sample_rate=24000,
                            num_channels=1,
                        )
                    )
                if not item.done.done():
                    item.done.set_result(None)
            except Exception as exc:
                self._speech_error = exc
                if not item.done.done():
                    item.done.set_exception(exc)
            finally:
                self._speech_queue.task_done()

    async def _queue_speech(
        self,
        text: str,
        display_text: str,
        *,
        tool_feedback: bool = False,
    ) -> asyncio.Future[None]:
        loop = asyncio.get_running_loop()
        done: asyncio.Future[None] = loop.create_future()
        if not text.strip():
            done.set_result(None)
            return done
        self._speech_futures.append(done)
        if not self._tts_started:
            self._tts_started = time.perf_counter()
        await self._on_answer(display_text)
        audio_task = asyncio.create_task(self._synthesize_segment(text))
        self._audio_tasks.append(audio_task)
        item = SpeechSegment(
            text=text,
            # Start synthesis immediately. The delivery worker preserves
            # sentence order while later sentences are prefetched in parallel.
            audio_task=audio_task,
            done=done,
        )
        await self._speech_queue.put(item)
        if self._speech_worker is None or self._speech_worker.done():
            self._speech_worker = asyncio.create_task(self._deliver_speech())
        if tool_feedback or self._tool_feedback_done is None:
            self._tool_calls.feedback_queued = True
            self._tool_feedback_done = done
        return done

    @staticmethod
    def _ready_sentences(text: str) -> tuple[list[str], str]:
        """Return complete, speakable sentences and an unfinished tail."""
        pieces: list[str] = []
        start = 0
        for match in re.finditer(r"[。！？!?；;\n]+", text):
            end = match.end()
            piece = text[start:end].strip()
            if piece:
                pieces.append(piece)
            start = end
        return pieces, text[start:]

    async def _flush_ready_sentences(self) -> None:
        ready, self._pending_text = self._ready_sentences(self._pending_text)
        for sentence in ready:
            await self._queue_speech(sentence, "".join(self._parts).strip())

    async def ensure_tool_feedback(self, tool_name: str) -> None:
        """Make tool activity audible before the potentially slow call starts."""
        if self._tool_feedback_done is None:
            if any(
                marker in tool_name
                for marker in ("set_", "run_", "create_", "delete_", "update_")
            ):
                message = "好的，正在为你操作。"
            else:
                message = "好的，我来查一下。"
            self._tool_feedback_done = await self._queue_speech(
                message,
                message,
                tool_feedback=True,
            )
        await self._tool_feedback_done

    async def close(self) -> None:
        for task in self._audio_tasks:
            if not task.done():
                task.cancel()
        if self._speech_worker and not self._speech_worker.done():
            self._speech_worker.cancel()
        await asyncio.gather(
            *self._audio_tasks,
            *([self._speech_worker] if self._speech_worker else []),
            return_exceptions=True,
        )
        for future in self._speech_futures:
            if future.done() and not future.cancelled():
                future.exception()
            elif not future.done():
                future.cancel()
        self._speech_worker = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self._tool_calls.response_started()
            self._parts.clear()
            self._pending_text = ""
            self._llm_started = time.perf_counter()
        elif isinstance(frame, LLMTextFrame):
            self._parts.append(frame.text)
            self._pending_text += frame.text
            await self._flush_ready_sentences()
        elif isinstance(frame, LLMFullResponseEndFrame):
            text = "".join(self._parts).strip()
            if self._llm_started:
                self._result.stage_ms["llm"] = int(
                    (time.perf_counter() - self._llm_started) * 1000
                )
            # Function handlers are scheduled alongside the requesting
            # response. Give their lifecycle event a brief chance to arrive.
            await asyncio.sleep(0.2)
            if self._pending_text.strip():
                await self._queue_speech(self._pending_text.strip(), text)
                self._pending_text = ""
            # A final response must not complete until every prefetched
            # sentence has reached the downstream audio callback. For a
            # tool-requesting response, the handler itself waits for audible
            # feedback before it starts the tool.
            if text and not self._tool_calls.blocks_completion:
                await self._speech_queue.join()
                await asyncio.gather(
                    *self._speech_futures,
                    return_exceptions=True,
                )
                if self._speech_error:
                    raise self._speech_error
                if self._tts_started:
                    self._result.stage_ms["tts"] = int(
                        (time.perf_counter() - self._tts_started) * 1000
                    )
                if self._speech_worker and not self._speech_worker.done():
                    self._speech_worker.cancel()
                    await asyncio.gather(
                        self._speech_worker,
                        return_exceptions=True,
                    )
                self._speech_worker = None
        await self.push_frame(frame, direction)


class MockLLMProcessor(FrameProcessor):
    def __init__(self, providers: VoiceProviders, result: PipelineResult):
        super().__init__()
        self._providers = providers
        self._result = result

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            await self.push_frame(frame, direction)
            started = time.perf_counter()
            answer = await self._providers.mock_answer()
            self._result.stage_ms["llm"] = int(
                (time.perf_counter() - started) * 1000
            )
            await self.push_frame(LLMFullResponseStartFrame())
            await self.push_frame(LLMTextFrame(answer))
            await self.push_frame(LLMFullResponseEndFrame())
            return
        await self.push_frame(frame, direction)


class PiAgentProcessor(FrameProcessor):
    """Maps official Pi RPC events into the existing Pipecat text/TTS frames."""

    def __init__(
        self,
        text_agent: TextAgent,
        session_id: str,
        result: PipelineResult,
        tool_calls: ToolCallTracker,
        announce_tool: Callable[[str], Awaitable[None]],
    ):
        super().__init__()
        self._text_agent = text_agent
        self._session_id = session_id
        self._result = result
        self._tool_calls = tool_calls
        self._announce_tool = announce_tool
        self._active_tool_ids: dict[str, str] = {}

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if not isinstance(frame, TranscriptionFrame):
            await self.push_frame(frame, direction)
            return

        await self.push_frame(frame, direction)
        await self.push_frame(LLMFullResponseStartFrame())
        started = time.perf_counter()
        emitted_parts: list[str] = []

        async def on_text(delta: str) -> None:
            emitted_parts.append(delta)
            await self.push_frame(LLMTextFrame(delta))

        async def on_tool(
            phase: str,
            name: str,
            event: dict[str, Any],
        ) -> None:
            event_id = str(
                event.get("toolCallId")
                or event.get("tool_call_id")
                or f"{name}:{len(self._active_tool_ids)}"
            )
            if phase == "start":
                self._active_tool_ids[name] = event_id
                self._tool_calls.started([event_id])
                await self._announce_tool(name)
            elif phase == "end":
                tracked_id = self._active_tool_ids.pop(name, event_id)
                self._tool_calls.finished(tracked_id)

        try:
            answer = await self._text_agent.prompt(
                self._session_id,
                frame.text,
                on_text,
                on_tool,
            )
            # RPC normally streams deltas. Keep a defensive fallback for a
            # compatible headless host that only returns a terminal answer.
            if not emitted_parts and answer:
                await self.push_frame(LLMTextFrame(answer))
            self._result.stage_ms["llm"] = int(
                (time.perf_counter() - started) * 1000
            )
            # Pi owns all internal tool-follow-up turns and only returns after
            # the final answer, so there is no additional Pipecat LLM turn to
            # wait for at this boundary.
            self._tool_calls.followup_required = False
            await self.push_frame(LLMFullResponseEndFrame())
        except Exception as exc:
            await self.push_frame(ErrorFrame(error=str(exc)))


class TranscriptTap(FrameProcessor):
    def __init__(
        self,
        result: PipelineResult,
        on_transcript: TranscriptCallback,
    ):
        super().__init__()
        self._result = result
        self._on_transcript = on_transcript

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            self._result.transcript = frame.text
            await self._on_transcript(frame.text)
        await self.push_frame(frame, direction)


class ResultCollector(FrameProcessor):
    def __init__(
        self,
        result: PipelineResult,
        on_audio: AudioCallback,
        tool_calls: ToolCallTracker | None = None,
    ):
        super().__init__()
        self._result = result
        self._on_audio = on_audio
        self._tool_calls = tool_calls or ToolCallTracker()
        self._answer_parts: list[str] = []
        self.completed = asyncio.Event()
        self.error: str | None = None
        self._completion_check: asyncio.Task[None] | None = None

    def _cancel_completion_check(self) -> None:
        if self._completion_check and not self._completion_check.done():
            self._completion_check.cancel()
        self._completion_check = None

    async def _complete_if_no_tool_followup(self) -> None:
        # Pipecat schedules function handlers asynchronously after parsing an
        # LLM response. Allow that task to start before declaring a response
        # with no currently observed tool calls terminal.
        await asyncio.sleep(0.2)
        if not self._tool_calls.blocks_completion:
            self.completed.set()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self._cancel_completion_check()
            self._tool_calls.response_started()
            # A tool-backed answer contains more than one LLM response: an
            # optional acknowledgement/tool request, followed by the answer
            # generated from the tool result. Keep only the current response
            # as the persisted/displayed answer.
            self._answer_parts.clear()
        elif isinstance(frame, FunctionCallsStartedFrame):
            # Pipecat emits this synchronously before scheduling the tool
            # handlers, so it closes the race where the first response-end
            # frame can arrive before FunctionCallInProgressFrame.
            self._tool_calls.started(call.tool_call_id for call in frame.function_calls)
        elif isinstance(frame, FunctionCallInProgressFrame):
            self._tool_calls.started([frame.tool_call_id])
        elif isinstance(frame, FunctionCallResultFrame):
            is_final = frame.properties.is_final if frame.properties else True
            if is_final:
                self._tool_calls.finished(frame.tool_call_id)
        elif isinstance(frame, LLMTextFrame):
            self._answer_parts.append(frame.text)
        elif isinstance(frame, TTSAudioRawFrame):
            self._result.audio_bytes += len(frame.audio)
            await self._on_audio(frame.audio)
        elif isinstance(frame, LLMFullResponseEndFrame):
            self._result.answer = "".join(self._answer_parts).strip()
            # Do not terminate the Pipecat task at the end of the response
            # that requested a function call. Its result is fed back into the
            # context and a second LLM response contains the actual answer.
            # Grouped tool execution may also emit an empty coordination
            # response between the final tool result and that answer.
            self._cancel_completion_check()
            if self._result.answer:
                self._completion_check = asyncio.create_task(
                    self._complete_if_no_tool_followup()
                )
        elif isinstance(frame, ErrorFrame):
            self._cancel_completion_check()
            self.error = frame.error
            self.completed.set()
        await self.push_frame(frame, direction)


class PipecatRuntime:
    """Builds one isolated Pipecat pipeline for each BOX-3 WebSocket response."""

    engine = "Pipecat"
    engine_version = version("pipecat-ai")

    def __init__(
        self,
        settings: Settings,
        providers: VoiceProviders,
        diagnostics: DiagnosticsStore,
        text_agent: TextAgent,
    ):
        self.settings = settings
        self.providers = providers
        self.diagnostics = diagnostics
        self.text_agent = text_agent

    def _pi_pipeline(
        self,
        stt: ProviderSTTService,
        transcript_tap: TranscriptTap,
        tts: ProviderTTSProcessor,
        collector: ResultCollector,
        result: PipelineResult,
        session_id: str,
        tool_calls: ToolCallTracker,
    ) -> Pipeline:
        return Pipeline(
            [
                stt,
                transcript_tap,
                PiAgentProcessor(
                    self.text_agent,
                    session_id,
                    result,
                    tool_calls,
                    tts.ensure_tool_feedback,
                ),
                tts,
                collector,
            ]
        )

    async def run(
        self,
        pcm: bytes,
        history: list[dict[str, Any]],
        client_instructions: str,
        session_id: str,
        on_transcript: TranscriptCallback,
        on_answer: AnswerCallback,
        on_audio: AudioCallback,
    ) -> PipelineResult:
        result = PipelineResult()
        stt = ProviderSTTService(self.providers, result)
        transcript_tap = TranscriptTap(result, on_transcript)
        tool_calls = ToolCallTracker()
        tts = ProviderTTSProcessor(self.providers, result, on_answer, tool_calls)
        collector = ResultCollector(result, on_audio, tool_calls)
        if self.settings.mock_mode:
            pipeline = Pipeline(
                [
                    stt,
                    transcript_tap,
                    MockLLMProcessor(self.providers, result),
                    tts,
                    collector,
                ]
            )
        else:
            pipeline = self._pi_pipeline(
                stt,
                transcript_tap,
                tts,
                collector,
                result,
                session_id,
                tool_calls,
            )

        task = PipelineTask(
            pipeline,
            params=PipelineParams(
                audio_in_sample_rate=16000,
                audio_out_sample_rate=24000,
                enable_metrics=True,
                enable_usage_metrics=True,
            ),
            enable_rtvi=False,
            enable_turn_tracking=True,
            conversation_id=session_id,
        )

        runner = PipelineRunner(handle_sigint=False, handle_sigterm=False)
        started = time.perf_counter()
        runner_task = asyncio.create_task(runner.run(task))
        try:
            await task.queue_frames(
                [
                    UserStartedSpeakingFrame(),
                    InputAudioRawFrame(
                        audio=pcm,
                        sample_rate=16000,
                        num_channels=1,
                    ),
                    UserStoppedSpeakingFrame(),
                ]
            )
            await asyncio.wait_for(
                collector.completed.wait(),
                timeout=self.settings.pipeline_timeout_seconds,
            )
            if collector.error:
                raise RuntimeError(collector.error)
            if not result.transcript:
                raise RuntimeError("Pipecat pipeline returned no transcription")
            if not result.answer:
                raise RuntimeError("Pipecat pipeline returned no answer")
            await task.queue_frame(EndFrame())
            await runner_task
        except asyncio.CancelledError:
            await task.cancel(reason="ESP32 response.cancel")
            await asyncio.gather(runner_task, return_exceptions=True)
            await tts.close()
            raise
        except Exception:
            # Pipeline timeouts and provider/tool failures must not leave a
            # runner or MCP function-call task alive after the WebSocket has
            # already reported an error to the device.
            await task.cancel(reason="Pipecat response failed")
            await asyncio.gather(runner_task, return_exceptions=True)
            await tts.close()
            raise
        await tts.close()
        result.stage_ms["pipeline_total"] = int(
            (time.perf_counter() - started) * 1000
        )
        self.diagnostics.record_event(
            session_id,
            "info",
            "pipecat",
            "Pipecat Pipeline 已完成",
            {
                "engine_version": self.engine_version,
                "stages_ms": result.stage_ms,
                "output_audio_bytes": result.audio_bytes,
            },
        )
        return result
