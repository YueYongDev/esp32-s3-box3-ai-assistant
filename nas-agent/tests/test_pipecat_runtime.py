import asyncio

import pytest
from pipecat.frames.frames import (
    FunctionCallFromLLM,
    FunctionCallInProgressFrame,
    FunctionCallResultFrame,
    FunctionCallsStartedFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TranscriptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from app.pipecat_runtime import (
    PipelineResult,
    PiAgentProcessor,
    ProviderTTSProcessor,
    ResultCollector,
    ToolCallTracker,
)


async def ignore_audio(_: bytes) -> None:
    pass


class FakeTextAgent:
    engine = "Pi"
    engine_version = "test"

    async def prompt(self, session_id, text, on_text, on_tool):
        assert session_id == "session-pi"
        assert text == "打开灯"
        await on_tool(
            "start",
            "mcp__mijia_set_device_property",
            {"toolCallId": "call-1"},
        )
        await on_tool(
            "end",
            "mcp__mijia_set_device_property",
            {"toolCallId": "call-1"},
        )
        await on_text("灯已经打开。")
        return "灯已经打开。"

    async def abort(self, session_id):
        pass

    async def close_session(self, session_id):
        pass

    async def close(self):
        pass


class FakeVoiceProviders:
    def __init__(self) -> None:
        self.synthesized: list[str] = []

    async def synthesize(self, text: str):
        self.synthesized.append(text)
        yield b"\x00\x00"


@pytest.mark.asyncio
async def test_pi_agent_processor_maps_rpc_events_to_pipecat_frames():
    result = PipelineResult()
    tool_calls = ToolCallTracker()
    announcements = []

    async def announce(name):
        announcements.append(name)

    processor = PiAgentProcessor(
        FakeTextAgent(),
        "session-pi",
        result,
        tool_calls,
        announce,
    )
    pushed = []

    async def capture(frame, direction=FrameDirection.DOWNSTREAM):
        pushed.append(frame)

    processor.push_frame = capture
    await processor.process_frame(
        TranscriptionFrame(
            text="打开灯",
            user_id="box3",
            timestamp="2026-07-27T00:00:00Z",
            finalized=True,
        ),
        FrameDirection.DOWNSTREAM,
    )

    assert announcements == ["mcp__mijia_set_device_property"]
    assert any(
        isinstance(frame, LLMTextFrame) and frame.text == "灯已经打开。"
        for frame in pushed
    )
    assert isinstance(pushed[-1], LLMFullResponseEndFrame)
    assert not tool_calls.blocks_completion
    assert result.stage_ms["llm"] >= 0


@pytest.mark.asyncio
async def test_tts_speaks_tool_progress_and_streams_followup_answer():
    result = PipelineResult()
    providers = FakeVoiceProviders()
    answers: list[str] = []

    async def capture_answer(text: str) -> None:
        answers.append(text)

    tool_calls = ToolCallTracker()
    processor = ProviderTTSProcessor(
        providers, result, capture_answer, tool_calls
    )
    direction = FrameDirection.DOWNSTREAM

    tool_calls.started(["call-1"])
    await processor.process_frame(LLMFullResponseStartFrame(), direction)
    await processor.process_frame(LLMTextFrame("我来看看。"), direction)
    await processor.process_frame(LLMFullResponseEndFrame(), direction)
    await asyncio.wait_for(processor._tool_feedback_done, timeout=0.5)
    assert answers == ["我来看看。"]
    assert providers.synthesized == ["我来看看。"]

    tool_calls.finished("call-1")
    await processor.process_frame(LLMFullResponseStartFrame(), direction)
    await processor.process_frame(LLMTextFrame("你家有 71 台设备。"), direction)
    await processor.process_frame(LLMFullResponseEndFrame(), direction)
    assert answers == ["我来看看。", "你家有 71 台设备。"]
    assert providers.synthesized == ["我来看看。", "你家有 71 台设备。"]
    await processor.close()


@pytest.mark.asyncio
async def test_tts_announces_function_only_tool_before_execution():
    result = PipelineResult()
    providers = FakeVoiceProviders()
    answers: list[str] = []

    async def capture_answer(text: str) -> None:
        answers.append(text)

    processor = ProviderTTSProcessor(
        providers,
        result,
        capture_answer,
        ToolCallTracker(),
    )

    await processor.ensure_tool_feedback("mcp__mijia__set_device_property")

    assert answers == ["好的，正在为你操作。"]
    assert providers.synthesized == ["好的，正在为你操作。"]
    await processor.close()


@pytest.mark.asyncio
async def test_tts_starts_first_sentence_before_response_end():
    result = PipelineResult()
    providers = FakeVoiceProviders()
    answers: list[str] = []

    async def capture_answer(text: str) -> None:
        answers.append(text)

    processor = ProviderTTSProcessor(
        providers,
        result,
        capture_answer,
        ToolCallTracker(),
    )
    direction = FrameDirection.DOWNSTREAM

    await processor.process_frame(LLMFullResponseStartFrame(), direction)
    await processor.process_frame(LLMTextFrame("第一句。"), direction)
    await asyncio.wait_for(processor._tool_feedback_done, timeout=0.5)

    assert answers == ["第一句。"]
    assert providers.synthesized == ["第一句。"]
    await processor.process_frame(LLMTextFrame("第二句。"), direction)
    await processor.process_frame(LLMFullResponseEndFrame(), direction)
    assert providers.synthesized == ["第一句。", "第二句。"]
    await processor.close()


@pytest.mark.asyncio
async def test_collector_waits_for_tool_followup_answer():
    result = PipelineResult()
    collector = ResultCollector(result, ignore_audio)
    direction = FrameDirection.DOWNSTREAM

    await collector.process_frame(LLMFullResponseStartFrame(), direction)
    await collector.process_frame(LLMTextFrame("我来看看。"), direction)
    await collector.process_frame(
        FunctionCallsStartedFrame(
            function_calls=[
                FunctionCallFromLLM(
                    function_name="mcp__mijia__list_devices",
                    tool_call_id="call-1",
                    arguments={},
                    context=None,
                )
            ]
        ),
        direction,
    )
    # The in-progress frame may be scheduled after the first response-end
    # frame; seeing the started frame must already be enough to keep the
    # collector open.
    await collector.process_frame(LLMFullResponseEndFrame(), direction)

    assert not collector.completed.is_set()
    assert result.answer == "我来看看。"

    await collector.process_frame(
        FunctionCallInProgressFrame(
            function_name="mcp__mijia__list_devices",
            tool_call_id="call-1",
            arguments={},
        ),
        direction,
    )
    await collector.process_frame(
        FunctionCallResultFrame(
            function_name="mcp__mijia__list_devices",
            tool_call_id="call-1",
            arguments={},
            result={"result": "3 devices"},
        ),
        direction,
    )
    await collector.process_frame(LLMFullResponseStartFrame(), direction)
    await collector.process_frame(
        LLMTextFrame("你家目前有 3 台小米设备。"),
        direction,
    )
    await collector.process_frame(LLMFullResponseEndFrame(), direction)

    await asyncio.wait_for(collector.completed.wait(), timeout=0.5)
    assert result.answer == "你家目前有 3 台小米设备。"


@pytest.mark.asyncio
async def test_collector_completes_a_normal_answer_without_tools():
    result = PipelineResult()
    collector = ResultCollector(result, ignore_audio)
    direction = FrameDirection.DOWNSTREAM

    await collector.process_frame(LLMFullResponseStartFrame(), direction)
    await collector.process_frame(LLMTextFrame("普通回答。"), direction)
    await collector.process_frame(LLMFullResponseEndFrame(), direction)

    await asyncio.wait_for(collector.completed.wait(), timeout=0.5)
    assert result.answer == "普通回答。"


@pytest.mark.asyncio
async def test_collector_ignores_empty_tool_coordination_response():
    result = PipelineResult()
    tool_calls = ToolCallTracker()
    collector = ResultCollector(result, ignore_audio, tool_calls)
    direction = FrameDirection.DOWNSTREAM

    await collector.process_frame(LLMFullResponseStartFrame(), direction)
    await collector.process_frame(LLMFullResponseEndFrame(), direction)
    await asyncio.sleep(0.25)
    assert not collector.completed.is_set()

    await collector.process_frame(LLMFullResponseStartFrame(), direction)
    await collector.process_frame(LLMTextFrame("两个工具都查询完成。"), direction)
    await collector.process_frame(LLMFullResponseEndFrame(), direction)

    await asyncio.wait_for(collector.completed.wait(), timeout=0.5)
    assert result.answer == "两个工具都查询完成。"


@pytest.mark.asyncio
async def test_lifecycle_tracker_blocks_completion_without_downstream_tool_frames():
    result = PipelineResult()
    tool_calls = ToolCallTracker()
    collector = ResultCollector(result, ignore_audio, tool_calls)
    direction = FrameDirection.DOWNSTREAM

    # Pipecat's lifecycle event runs before the handler is scheduled, while
    # its broadcast frames may never traverse this downstream collector.
    tool_calls.started(["call-event-only"])
    await collector.process_frame(LLMFullResponseStartFrame(), direction)
    await collector.process_frame(LLMTextFrame("我来看看。"), direction)
    await collector.process_frame(LLMFullResponseEndFrame(), direction)
    assert not collector.completed.is_set()

    # The handler clears the tracker immediately before result_callback()
    # triggers the follow-up LLM inference.
    tool_calls.finished("call-event-only")
    await collector.process_frame(LLMFullResponseStartFrame(), direction)
    await collector.process_frame(LLMTextFrame("一共有 8 台设备。"), direction)
    await collector.process_frame(LLMFullResponseEndFrame(), direction)

    await asyncio.wait_for(collector.completed.wait(), timeout=0.5)
    assert result.answer == "一共有 8 台设备。"


@pytest.mark.asyncio
async def test_tool_handler_starting_just_after_response_end_wins_race():
    result = PipelineResult()
    tool_calls = ToolCallTracker()
    collector = ResultCollector(result, ignore_audio, tool_calls)
    direction = FrameDirection.DOWNSTREAM

    await collector.process_frame(LLMFullResponseStartFrame(), direction)
    await collector.process_frame(LLMTextFrame("我来看看。"), direction)
    await collector.process_frame(LLMFullResponseEndFrame(), direction)

    # This is the physical-device failure ordering: Pipecat emits the first
    # response-end, then its scheduled function handler begins immediately.
    await asyncio.sleep(0)
    tool_calls.started(["late-call"])
    await asyncio.sleep(0.25)
    assert not collector.completed.is_set()

    tool_calls.finished("late-call")
    await collector.process_frame(LLMFullResponseStartFrame(), direction)
    await collector.process_frame(LLMTextFrame("查询完成，一共有 71 台。"), direction)
    await collector.process_frame(LLMFullResponseEndFrame(), direction)

    await asyncio.wait_for(collector.completed.wait(), timeout=0.5)
    assert result.answer == "查询完成，一共有 71 台。"
