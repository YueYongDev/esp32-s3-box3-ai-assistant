from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .agent_catalog import AgentCatalog
from .config import Settings
from .diagnostics import DiagnosticsStore


logger = logging.getLogger("box3-nas-agent.pi-rpc")

TextCallback = Callable[[str], Awaitable[None]]
ToolCallback = Callable[[str, str, dict[str, Any]], Awaitable[None]]


class TextAgent(Protocol):
    engine: str
    engine_version: str

    async def prompt(
        self,
        session_id: str,
        text: str,
        on_text: TextCallback,
        on_tool: ToolCallback,
    ) -> str: ...

    async def abort(self, session_id: str) -> None: ...

    async def close_session(self, session_id: str) -> None: ...

    async def reload(self) -> None: ...

    async def close(self) -> None: ...


@dataclass
class PiPromptResult:
    text_parts: list[str] = field(default_factory=list)
    tools: list[dict[str, Any]] = field(default_factory=list)
    accepted: bool = False

    @property
    def text(self) -> str:
        return "".join(self.text_parts).strip()


class PiRpcError(RuntimeError):
    pass


class PiRpcSession:
    """One long-lived official Pi RPC process bound to one device conversation."""

    def __init__(
        self,
        session_id: str,
        command: list[str],
        cwd: Path,
        env: dict[str, str],
        diagnostics: DiagnosticsStore,
        timeout_seconds: float,
    ):
        self.session_id = session_id
        self.command = command
        self.cwd = cwd
        self.env = env
        self.diagnostics = diagnostics
        self.timeout_seconds = timeout_seconds
        self.process: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._prompt_lock = asyncio.Lock()

    async def start(self) -> None:
        if self.process and self.process.returncode is None:
            return
        self.cwd.mkdir(parents=True, exist_ok=True)
        self.process = await asyncio.create_subprocess_exec(
            *self.command,
            cwd=self.cwd,
            env=self.env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        self.diagnostics.record_event(
            self.session_id,
            "info",
            "pi",
            "Pi RPC 会话已启动",
            {"pid": self.process.pid},
        )

    async def _drain_stderr(self) -> None:
        assert self.process and self.process.stderr
        while line := await self.process.stderr.readline():
            message = line.decode("utf-8", errors="replace").strip()
            if message:
                logger.info("Pi[%s]: %s", self.session_id, message)

    async def _write(self, payload: dict[str, Any]) -> None:
        await self.start()
        assert self.process and self.process.stdin
        if self.process.returncode is not None:
            raise PiRpcError(f"Pi RPC 已退出：{self.process.returncode}")
        self.process.stdin.write(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
            + b"\n"
        )
        await self.process.stdin.drain()

    async def _read_event(self) -> dict[str, Any]:
        assert self.process and self.process.stdout
        line = await self.process.stdout.readline()
        if not line:
            return_code = await self.process.wait()
            raise PiRpcError(f"Pi RPC 输出意外结束：{return_code}")
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise PiRpcError("Pi RPC 返回了无效 JSONL") from exc
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise PiRpcError("Pi RPC 事件格式无效")
        return event

    async def prompt(
        self,
        text: str,
        on_text: TextCallback,
        on_tool: ToolCallback,
    ) -> str:
        async with self._prompt_lock:
            request_id = f"turn-{uuid.uuid4()}"
            result = PiPromptResult()
            await self._write(
                {
                    "id": request_id,
                    "type": "prompt",
                    "message": text,
                }
            )

            async def consume() -> str:
                while True:
                    event = await self._read_event()
                    event_type = event["type"]
                    if (
                        event_type == "response"
                        and event.get("id") == request_id
                        and event.get("command") == "prompt"
                    ):
                        if not event.get("success"):
                            raise PiRpcError(
                                str(event.get("error") or "Pi 拒绝了 prompt")
                            )
                        result.accepted = True
                    elif event_type == "message_update":
                        assistant_event = event.get("assistantMessageEvent") or {}
                        if assistant_event.get("type") == "text_delta":
                            delta = str(assistant_event.get("delta") or "")
                            if delta:
                                result.text_parts.append(delta)
                                await on_text(delta)
                    elif event_type in {
                        "tool_execution_start",
                        "tool_execution_update",
                        "tool_execution_end",
                    }:
                        phase = event_type.removeprefix("tool_execution_")
                        tool_name = str(
                            event.get("toolName")
                            or event.get("tool_name")
                            or "unknown"
                        )
                        tool_event = {
                            key: value
                            for key, value in event.items()
                            if key not in {"type"}
                        }
                        if phase == "end":
                            result.tools.append(
                                {
                                    "name": tool_name,
                                    "is_error": bool(event.get("isError")),
                                }
                            )
                        await on_tool(phase, tool_name, tool_event)
                    elif event_type == "extension_error":
                        self.diagnostics.record_event(
                            self.session_id,
                            "error",
                            "pi-extension",
                            str(event.get("error") or "Pi extension error"),
                            {"event": event},
                        )
                    elif event_type == "agent_settled":
                        if not result.accepted:
                            raise PiRpcError("Pi 会话结束前未确认 prompt")
                        if not result.text:
                            raise PiRpcError("Pi Agent 未返回文本")
                        self.diagnostics.record_event(
                            self.session_id,
                            "info",
                            "pi",
                            "Pi Agent 回合已完成",
                            {
                                "tools": result.tools,
                                "characters": len(result.text),
                            },
                        )
                        return result.text

            try:
                return await asyncio.wait_for(
                    consume(),
                    timeout=self.timeout_seconds,
                )
            except asyncio.CancelledError:
                await self.abort()
                raise
            except TimeoutError as exc:
                await self.abort()
                raise PiRpcError("Pi Agent 回合超时") from exc

    async def abort(self) -> None:
        if not self.process or self.process.returncode is not None:
            return
        try:
            await self._write({"type": "abort"})
        except (BrokenPipeError, ConnectionError, PiRpcError):
            pass

    async def close(self) -> None:
        process = self.process
        if not process:
            return
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=3)
            except TimeoutError:
                process.kill()
                await process.wait()
        if self._stderr_task:
            await asyncio.gather(self._stderr_task, return_exceptions=True)
        self.process = None
        self._stderr_task = None


class PiRpcRuntime:
    engine = "Pi Coding Agent RPC"

    def __init__(
        self,
        settings: Settings,
        catalog: AgentCatalog,
        diagnostics: DiagnosticsStore,
    ):
        self.settings = settings
        self.catalog = catalog
        self.diagnostics = diagnostics
        self.engine_version = settings.pi_version
        self._sessions: dict[str, PiRpcSession] = {}
        self._lock = asyncio.Lock()

    def _write_model_config(self) -> None:
        agent_dir = self.catalog.root / "agent"
        agent_dir.mkdir(parents=True, exist_ok=True)
        model_config = {
            "providers": {
                self.settings.pi_provider: {
                    "baseUrl": self.settings.llm_base_url.rstrip("/") + "/v1"
                    if not self.settings.llm_base_url.rstrip("/").endswith("/v1")
                    else self.settings.llm_base_url.rstrip("/"),
                    "api": "openai-completions",
                    "apiKey": "$BOX3_LLM_API_KEY",
                    "authHeader": True,
                    "compat": {
                        "supportsDeveloperRole": False,
                        "supportsReasoningEffort": False,
                    },
                    "models": [
                        {
                            "id": self.settings.llm_model,
                            "name": self.settings.llm_model,
                            "reasoning": False,
                            "input": ["text"],
                            "contextWindow": 128000,
                            "maxTokens": 8192,
                        }
                    ],
                }
            }
        }
        path = agent_dir / "models.json"
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_text(
            json.dumps(model_config, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)

    def _write_sandbox_config(self) -> None:
        """Keep Pi's built-in read tool inside the Agent/Skills directories."""
        sandbox_dir = self.catalog.root / ".pi"
        sandbox_dir.mkdir(parents=True, exist_ok=True)
        allow_read = [
            str(self.catalog.root.resolve()),
            *[
                str(path.resolve())
                for path in self.catalog.enabled_skill_paths()
            ],
        ]
        sandbox_config = {
            "enabled": True,
            "allowBrowserProcess": False,
            "network": {
                "allowLocalBinding": False,
                "allowAllUnixSockets": False,
                "allowedDomains": [],
                "deniedDomains": [],
            },
            "filesystem": {
                "denyRead": ["/", "/app", "/home", "/Users"],
                "allowRead": sorted(set(allow_read)),
                "allowWrite": [],
                "denyWrite": [
                    ".env",
                    ".env.*",
                    "*.pem",
                    "*.key",
                    "*.sqlite3",
                ],
            },
        }
        path = sandbox_dir / "sandbox.json"
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_text(
            json.dumps(sandbox_config, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)

    def _command(self) -> list[str]:
        self._write_model_config()
        self._write_sandbox_config()
        command = shlex.split(self.settings.pi_command)
        if not command:
            raise PiRpcError("PI_COMMAND 不能为空")
        command.extend(
            [
                "--mode",
                "rpc",
                "--no-session",
                "--model",
                f"{self.settings.pi_provider}/{self.settings.llm_model}",
                "--system-prompt",
                self.settings.system_prompt,
                "--exclude-tools",
                "bash,edit,write,grep,find,ls",
                "--extension",
                self.settings.pi_mcp_extension,
                "--extension",
                self.settings.pi_sandbox_extension,
            ]
        )
        for path in self.catalog.enabled_skill_paths():
            command.extend(["--skill", str(path)])
        return command

    def _environment(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            {
                "PI_CODING_AGENT_DIR": str(self.catalog.root / "agent"),
                "MCP_UI_VIEWER": "none",
                "BOX3_LLM_API_KEY": self.settings.llm_api_key,
            }
        )
        return env

    async def _get_session(self, session_id: str) -> PiRpcSession:
        async with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                session = PiRpcSession(
                    session_id,
                    self._command(),
                    self.catalog.root,
                    self._environment(),
                    self.diagnostics,
                    self.settings.pipeline_timeout_seconds,
                )
                self._sessions[session_id] = session
            return session

    async def prompt(
        self,
        session_id: str,
        text: str,
        on_text: TextCallback,
        on_tool: ToolCallback,
    ) -> str:
        session = await self._get_session(session_id)
        return await session.prompt(text, on_text, on_tool)

    async def abort(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session:
            await session.abort()

    async def close_session(self, session_id: str) -> None:
        async with self._lock:
            session = self._sessions.pop(session_id, None)
        if session:
            await session.close()

    async def reload(self) -> None:
        """Apply new MCP/Skill configuration by recycling idle Pi sessions."""
        async with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        await asyncio.gather(
            *(session.close() for session in sessions),
            return_exceptions=True,
        )

    async def close(self) -> None:
        await self.reload()


class MockTextAgent:
    engine = "Mock Pi Agent"
    engine_version = "mock"

    async def prompt(
        self,
        session_id: str,
        text: str,
        on_text: TextCallback,
        on_tool: ToolCallback,
    ) -> str:
        del session_id, text, on_tool
        answer = "NAS Agent 模拟回复，语音链路正常。"
        await on_text(answer)
        return answer

    async def abort(self, session_id: str) -> None:
        del session_id

    async def close_session(self, session_id: str) -> None:
        del session_id

    async def reload(self) -> None:
        return None

    async def close(self) -> None:
        return None
