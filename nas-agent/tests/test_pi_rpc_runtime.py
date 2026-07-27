from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from app.diagnostics import DiagnosticsStore
from app.pi_rpc_runtime import PiRpcError, PiRpcRuntime, PiRpcSession
from app.agent_catalog import AgentCatalog
from app.config import Settings


@pytest.mark.asyncio
async def test_pi_rpc_session_streams_text_and_tool_events(tmp_path: Path):
    diagnostics = DiagnosticsStore(tmp_path / "data")
    diagnostics.start_session("session-1")
    session = PiRpcSession(
        "session-1",
        [sys.executable, str(Path(__file__).with_name("pi_rpc_fixture.py"))],
        tmp_path,
        {},
        diagnostics,
        2,
    )
    text_parts = []
    tools = []

    async def on_text(delta):
        text_parts.append(delta)

    async def on_tool(phase, name, event):
        tools.append((phase, name, event))

    answer = await session.prompt("设备", on_text, on_tool)

    assert answer == "客厅有一盏灯。"
    assert text_parts == ["客厅", "有一盏灯。"]
    assert [(phase, name) for phase, name, _ in tools] == [
        ("start", "mcp__mijia_list_devices"),
        ("end", "mcp__mijia_list_devices"),
    ]
    assert session.process is not None
    await session.close()
    diagnostics.close()


@pytest.mark.asyncio
async def test_pi_rpc_session_times_out_and_aborts(tmp_path: Path):
    diagnostics = DiagnosticsStore(tmp_path / "data")
    diagnostics.start_session("session-2")
    session = PiRpcSession(
        "session-2",
        [sys.executable, str(Path(__file__).with_name("pi_rpc_fixture.py"))],
        tmp_path,
        {},
        diagnostics,
        0.05,
    )

    async def ignore(*_):
        return None

    with pytest.raises(PiRpcError, match="超时"):
        await session.prompt("slow", ignore, ignore)

    await session.close()
    diagnostics.close()


@pytest.mark.asyncio
async def test_pi_rpc_session_cancellation_sends_abort(tmp_path: Path):
    diagnostics = DiagnosticsStore(tmp_path / "data")
    diagnostics.start_session("session-3")
    session = PiRpcSession(
        "session-3",
        [sys.executable, str(Path(__file__).with_name("pi_rpc_fixture.py"))],
        tmp_path,
        {},
        diagnostics,
        10,
    )

    async def ignore(*_):
        return None

    task = asyncio.create_task(session.prompt("slow", ignore, ignore))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await session.close()
    diagnostics.close()


def test_pi_runtime_writes_openai_compatible_model_without_secret(tmp_path: Path):
    settings = Settings(
        mock_mode=True,
        allow_unauthenticated_lan=True,
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm_base_url="https://api.example.com",
        llm_api_key="super-secret",
        llm_model="custom-chat",
        pi_command="pi",
        pi_mcp_extension="/extensions/mcp.ts",
    )
    catalog = AgentCatalog(settings.data_dir, settings.skills_dir)
    diagnostics = DiagnosticsStore(settings.data_dir)
    runtime = PiRpcRuntime(settings, catalog, diagnostics)

    command = runtime._command()
    config_text = (catalog.root / "agent" / "models.json").read_text(
        encoding="utf-8"
    )

    assert "box3/custom-chat" in command
    assert "https://api.example.com/v1" in config_text
    assert "$BOX3_LLM_API_KEY" in config_text
    assert "super-secret" not in config_text
    assert runtime._environment()["BOX3_LLM_API_KEY"] == "super-secret"
    diagnostics.close()
