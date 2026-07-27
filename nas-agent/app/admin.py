from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from .agent_catalog import CatalogError
from .runtime_config import (
    QWEN3_TTS_FLASH_VOICE_BY_ID,
    QWEN3_TTS_FLASH_VOICES,
    QWEN_TTS_VOICE_DOC_URL,
)


class TTSVoiceUpdate(BaseModel):
    voice: str


class AdminLogin(BaseModel):
    username: str
    password: str


class ModelConfigUpdate(BaseModel):
    asr_provider: Literal["aliyun_model_studio", "openai_compatible"]
    asr_base_url: str
    asr_api_key: str = ""
    asr_model: str
    asr_language: str = ""
    asr_enable_itn: bool = True
    llm_base_url: str
    llm_api_key: str = ""
    llm_model: str
    tts_provider: Literal["aliyun_model_studio", "openai_compatible"]
    tts_base_url: str
    tts_api_key: str = ""
    tts_model: str
    tts_language_type: str = "Chinese"
    tts_response_format: str = "pcm"


class McpServerUpdate(BaseModel):
    config: dict[str, Any]


class EnabledUpdate(BaseModel):
    enabled: bool


class McpSettingsUpdate(BaseModel):
    settings: dict[str, Any]


class SkillUpdate(BaseModel):
    description: str
    body: str


class SimulatorMessage(BaseModel):
    message: str
    session_id: str | None = None


def _safe_endpoint(value: str) -> str:
    parsed = urlsplit(value)
    if not parsed.hostname:
        return "未配置"
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{parsed.hostname}{port}"


ADMIN_SESSION_COOKIE = "box3_admin_session"
ADMIN_SESSION_SECONDS = 24 * 60 * 60
LOGIN_WINDOW_SECONDS = 5 * 60
LOGIN_MAX_FAILURES = 5


def _session_secret(username: str, password: str) -> bytes:
    return hashlib.sha256(
        f"box3-admin-session\0{username}\0{password}".encode()
    ).digest()


def _issue_admin_session(
    username: str,
    password: str,
    *,
    now: int | None = None,
) -> str:
    issued_at = int(time.time()) if now is None else now
    payload = json.dumps(
        {
            "sub": username,
            "exp": issued_at + ADMIN_SESSION_SECONDS,
        },
        separators=(",", ":"),
    ).encode()
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=")
    signature = hmac.new(
        _session_secret(username, password),
        encoded,
        hashlib.sha256,
    ).digest()
    return (
        encoded.decode()
        + "."
        + base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
    )


def _validate_admin_session(
    token: str,
    username: str,
    password: str,
    *,
    now: int | None = None,
) -> bool:
    try:
        encoded_text, signature_text = token.split(".", 1)
        encoded = encoded_text.encode()
        expected = hmac.new(
            _session_secret(username, password),
            encoded,
            hashlib.sha256,
        ).digest()
        supplied = base64.urlsafe_b64decode(
            signature_text + "=" * (-len(signature_text) % 4)
        )
        if not hmac.compare_digest(supplied, expected):
            return False
        payload = json.loads(
            base64.urlsafe_b64decode(
                encoded_text + "=" * (-len(encoded_text) % 4)
            )
        )
        current = int(time.time()) if now is None else now
        return (
            payload.get("sub") == username
            and isinstance(payload.get("exp"), int)
            and current < payload["exp"]
        )
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return False


def _page_headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; connect-src 'self'; "
            "img-src 'self' data:; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'"
        ),
    }


def create_admin_router(
    get_runtime: Callable[[], Any],
    started_monotonic: float,
) -> APIRouter:
    router = APIRouter()
    login_failures: dict[str, list[float]] = {}

    def authenticated_username(request: Request) -> str | None:
        settings = get_runtime().settings
        password = settings.effective_admin_password
        token = request.cookies.get(ADMIN_SESSION_COOKIE, "")
        if password and token and _validate_admin_session(
            token,
            settings.admin_username,
            password,
        ):
            return settings.admin_username
        return None

    def require_admin(request: Request) -> str:
        username = authenticated_username(request)
        if username is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="请先登录管理后台",
            )
        return username

    def client_key(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def login_is_limited(request: Request) -> bool:
        key = client_key(request)
        cutoff = time.monotonic() - LOGIN_WINDOW_SECONDS
        recent = [stamp for stamp in login_failures.get(key, []) if stamp > cutoff]
        login_failures[key] = recent
        return len(recent) >= LOGIN_MAX_FAILURES

    def record_login_failure(request: Request) -> None:
        login_failures.setdefault(client_key(request), []).append(time.monotonic())

    def clear_login_failures(request: Request) -> None:
        login_failures.pop(client_key(request), None)

    def valid_login(payload: AdminLogin) -> bool:
        settings = get_runtime().settings
        password = settings.effective_admin_password
        return (
            bool(password)
            and hmac.compare_digest(payload.username, settings.admin_username)
            and hmac.compare_digest(payload.password, password)
        )

    def require_action_header(request: Request) -> None:
        if request.headers.get("x-admin-action") != "box3-dashboard":
            raise HTTPException(status_code=403, detail="缺少管理操作确认标头")

    @router.get("/admin/login", response_class=HTMLResponse)
    async def admin_login_page(request: Request) -> HTMLResponse:
        if authenticated_username(request):
            return RedirectResponse("/admin", status_code=303)
        html = Path(__file__).with_name("login.html").read_text(encoding="utf-8")
        return HTMLResponse(html, headers=_page_headers())

    @router.post("/api/admin/login")
    async def admin_login(
        payload: AdminLogin,
        request: Request,
    ) -> JSONResponse:
        if login_is_limited(request):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="登录失败次数过多，请 5 分钟后重试",
            )
        if not valid_login(payload):
            record_login_failure(request)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="账号或密码不正确",
            )
        clear_login_failures(request)
        settings = get_runtime().settings
        response = JSONResponse({"ok": True, "redirect": "/admin"})
        response.set_cookie(
            ADMIN_SESSION_COOKIE,
            _issue_admin_session(
                settings.admin_username,
                settings.effective_admin_password,
            ),
            max_age=ADMIN_SESSION_SECONDS,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            path="/",
        )
        return response

    @router.post("/api/admin/logout")
    async def admin_logout(request: Request) -> JSONResponse:
        response = JSONResponse({"ok": True, "redirect": "/admin/login"})
        response.delete_cookie(
            ADMIN_SESSION_COOKIE,
            path="/",
            secure=request.url.scheme == "https",
            httponly=True,
            samesite="strict",
        )
        return response

    @router.get("/admin", response_class=HTMLResponse)
    async def admin_page(request: Request) -> HTMLResponse:
        if not authenticated_username(request):
            return RedirectResponse("/admin/login", status_code=303)
        html = Path(__file__).with_name("admin.html").read_text(encoding="utf-8")
        return HTMLResponse(html, headers=_page_headers())

    @router.get("/admin/assets/{asset_name}")
    async def admin_asset(asset_name: str) -> Response:
        assets = {
            "admin.css": "text/css; charset=utf-8",
            "admin.js": "application/javascript; charset=utf-8",
        }
        if asset_name not in assets:
            raise HTTPException(status_code=404, detail="资源不存在")
        content = Path(__file__).with_name(asset_name).read_text(encoding="utf-8")
        return Response(
            content,
            media_type=assets[asset_name],
            headers={
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get("/api/admin/overview")
    async def overview(_: str = Depends(require_admin)) -> dict[str, Any]:
        runtime = get_runtime()
        settings = runtime.settings
        return {
            **runtime.diagnostics.overview(),
            "uptime_seconds": int(time.monotonic() - started_monotonic),
            "mock_mode": settings.mock_mode,
            "store_transcripts": settings.store_transcripts,
            "retention_days": settings.diagnostics_retention_days,
            "pipeline": {
                "engine": runtime.text_agent.engine,
                "version": runtime.text_agent.engine_version,
                "voice_pipeline": runtime.pipecat.engine,
                "voice_pipeline_version": runtime.pipecat.engine_version,
            },
            "models": {
                "asr": {
                    "provider": settings.asr_provider,
                    "model": settings.asr_model,
                    "endpoint": _safe_endpoint(settings.asr_base_url),
                    "credential": bool(settings.effective_asr_api_key),
                },
                "llm": {
                    "provider": "openai_compatible",
                    "model": settings.llm_model,
                    "endpoint": _safe_endpoint(settings.llm_base_url),
                    "credential": bool(settings.llm_api_key),
                },
                "tts": {
                    "provider": settings.tts_provider,
                    "model": settings.tts_model,
                    "voice": settings.tts_voice,
                    "endpoint": _safe_endpoint(settings.tts_base_url),
                    "credential": bool(settings.effective_tts_api_key),
                },
            },
            "skills": [
                item["name"]
                for item in runtime.catalog.list_skills()
                if item["enabled"]
            ],
            "mcp_servers": sorted(
                runtime.catalog.list_mcp_servers()["mcpServers"]
            ),
            "agent_catalog": {
                "mcp_servers": len(
                    runtime.catalog.list_mcp_servers()["mcpServers"]
                ),
                "skills": len(runtime.catalog.list_skills()),
            },
        }

    @router.get("/api/admin/sessions")
    async def sessions(
        limit: int = 50,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        return {"items": get_runtime().diagnostics.sessions(limit)}

    @router.get("/api/admin/sessions/{session_id}")
    async def session_detail(
        session_id: str,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        diagnostics = get_runtime().diagnostics
        item = diagnostics.session(session_id)
        if item is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        return {
            "item": item,
            "messages": diagnostics.messages(session_id),
        }

    @router.get("/api/admin/events")
    async def events(
        limit: int = 100,
        level: str | None = None,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        selected_level = level if level in {"info", "warning", "error"} else None
        return {
            "items": get_runtime().diagnostics.events(limit, selected_level),
        }

    @router.post("/api/admin/simulator/messages")
    async def simulator_message(
        payload: SimulatorMessage,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        message = payload.message.strip()
        if not message:
            raise HTTPException(status_code=422, detail="消息不能为空")
        session_id = payload.session_id or f"sim-{uuid.uuid4()}"
        session = runtime.diagnostics.session(session_id)
        if session is None:
            runtime.diagnostics.start_session(
                session_id,
                client_ip=client_key(request),
                user_agent=request.headers.get("user-agent", ""),
                source="admin_simulator",
                display_name="后台 ESP 模拟器",
            )
        elif session["source"] != "admin_simulator":
            raise HTTPException(status_code=409, detail="不能向真实设备会话注入消息")

        runtime.diagnostics.record_message(
            session_id,
            "user",
            message,
            metadata={"input": "admin_simulator"},
        )
        text_parts: list[str] = []
        tools: list[dict[str, Any]] = []

        async def on_text(delta: str) -> None:
            text_parts.append(delta)

        async def on_tool(
            phase: str,
            name: str,
            event: dict[str, Any],
        ) -> None:
            tools.append({"phase": phase, "name": name, "event": event})

        try:
            answer = await runtime.text_agent.prompt(
                session_id,
                message,
                on_text,
                on_tool,
            )
        except Exception as exc:
            runtime.diagnostics.record_error(session_id, str(exc))
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        runtime.diagnostics.record_message(
            session_id,
            "assistant",
            answer,
            metadata={
                "output": "admin_simulator",
                "tools": tools,
            },
        )
        return {
            "ok": True,
            "session_id": session_id,
            "answer": answer,
            "tools": tools,
        }

    @router.delete("/api/admin/simulator/sessions/{session_id}")
    async def close_simulator_session(
        session_id: str,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        session = runtime.diagnostics.session(session_id)
        if session is None or session["source"] != "admin_simulator":
            raise HTTPException(status_code=404, detail="模拟会话不存在")
        await runtime.text_agent.close_session(session_id)
        runtime.diagnostics.finish_session(session_id)
        return {"ok": True}

    @router.get("/api/admin/tts/voices")
    async def tts_voices(_: str = Depends(require_admin)) -> dict[str, Any]:
        runtime = get_runtime()
        return {
            "current": runtime.settings.tts_voice,
            "model": runtime.settings.tts_model,
            "provider": runtime.settings.tts_provider,
            "source_url": QWEN_TTS_VOICE_DOC_URL,
            "items": [voice.as_dict() for voice in QWEN3_TTS_FLASH_VOICES],
        }

    @router.get("/api/admin/models/config")
    async def model_config(_: str = Depends(require_admin)) -> dict[str, Any]:
        runtime = get_runtime()
        return runtime.preferences.public_model_config(runtime.settings)

    @router.post("/api/admin/models/config")
    async def update_model_config(
        payload: ModelConfigUpdate,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        try:
            result = runtime.preferences.save_model_config(
                runtime.settings,
                payload.model_dump(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        runtime.diagnostics.record_event(
            None,
            "info",
            "models",
            "ASR / LLM / TTS 配置已从管理后台更新",
            {
                "asr_provider": runtime.settings.asr_provider,
                "asr_model": runtime.settings.asr_model,
                "llm_model": runtime.settings.llm_model,
                "tts_provider": runtime.settings.tts_provider,
                "tts_model": runtime.settings.tts_model,
            },
        )
        await runtime.text_agent.reload()
        return {
            "ok": True,
            "effective": "next_pi_session",
            "config": result,
        }

    @router.post("/api/admin/tts/voice")
    async def update_tts_voice(
        payload: TTSVoiceUpdate,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        voice_id = payload.voice.strip()
        voice = QWEN3_TTS_FLASH_VOICE_BY_ID.get(voice_id)
        if voice is None:
            raise HTTPException(status_code=422, detail="不支持的音色")
        if (
            runtime.settings.tts_provider != "aliyun_model_studio"
            or not runtime.settings.tts_model.startswith("qwen3-tts-flash")
        ):
            raise HTTPException(
                status_code=409,
                detail="音色热更新当前仅支持阿里云 qwen3-tts-flash",
            )
        previous = runtime.settings.tts_voice
        runtime.preferences.save_tts_voice(voice.id)
        runtime.settings.tts_voice = voice.id
        runtime.diagnostics.record_event(
            None,
            "info",
            "tts",
            "TTS 音色已从管理后台热更新",
            {
                "previous": previous,
                "current": voice.id,
                "name": voice.name,
            },
        )
        return {
            "ok": True,
            "voice": voice.as_dict(),
            "effective": "next_tts_request",
        }

    @router.get("/api/admin/mijia/status")
    async def mijia_status(_: str = Depends(require_admin)) -> dict[str, Any]:
        return get_runtime().mijia_auth.status()

    @router.post("/api/admin/mijia/login")
    async def mijia_login(
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        result = await asyncio.to_thread(runtime.mijia_auth.start_login)
        runtime.diagnostics.record_event(
            None,
            "warning" if result["status"] == "error" else "info",
            "mijia",
            "米家控制台登录状态更新",
            {
                "status": result["status"],
                "authenticated": result["authenticated"],
            },
        )
        return result

    @router.post("/api/admin/mcp/refresh")
    async def refresh_mcp(
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        await runtime.text_agent.reload()
        config = runtime.catalog.list_mcp_servers()
        runtime.diagnostics.record_event(
            None,
            "info",
            "mcp",
            "Pi MCP 配置已重新载入",
            {
                "servers": sorted(config["mcpServers"]),
            },
        )
        return {
            "ok": True,
            "servers": config["mcpServers"],
            "errors": [],
        }

    @router.get("/api/admin/mcp")
    async def list_mcp(_: str = Depends(require_admin)) -> dict[str, Any]:
        return get_runtime().catalog.list_mcp_servers()

    @router.put("/api/admin/mcp/settings")
    async def update_mcp_settings(
        payload: McpSettingsUpdate,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        try:
            settings = get_runtime().catalog.update_mcp_settings(payload.settings)
        except CatalogError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await get_runtime().text_agent.reload()
        return {"ok": True, "settings": settings, "effective": "next_pi_session"}

    @router.put("/api/admin/mcp/{name}")
    async def upsert_mcp(
        name: str,
        payload: McpServerUpdate,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        try:
            server = runtime.catalog.upsert_mcp_server(name, payload.config)
        except CatalogError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        runtime.diagnostics.record_event(
            None,
            "info",
            "mcp",
            f"MCP 服务已保存：{name}",
            {"server": name},
        )
        await runtime.text_agent.reload()
        return {"ok": True, "name": name, "config": server, "effective": "next_pi_session"}

    @router.delete("/api/admin/mcp/{name}")
    async def delete_mcp(
        name: str,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        if not runtime.catalog.delete_mcp_server(name):
            raise HTTPException(status_code=404, detail="MCP 服务不存在")
        runtime.diagnostics.record_event(
            None,
            "warning",
            "mcp",
            f"MCP 服务已删除：{name}",
        )
        await runtime.text_agent.reload()
        return {"ok": True, "effective": "next_pi_session"}

    @router.post("/api/admin/mcp/{name}/enabled")
    async def toggle_mcp(
        name: str,
        payload: EnabledUpdate,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        try:
            config = get_runtime().catalog.set_mcp_enabled(name, payload.enabled)
        except CatalogError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await get_runtime().text_agent.reload()
        return {
            "ok": True,
            "name": name,
            "config": config,
            "effective": "next_pi_session",
        }

    @router.post("/api/admin/skills/refresh")
    async def refresh_skills(
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        skills = runtime.catalog.list_skills()
        runtime.diagnostics.record_event(
            None,
            "info",
            "skills",
            "Skills 已手动刷新",
            {"skills": [item["name"] for item in skills]},
        )
        await runtime.text_agent.reload()
        return {"ok": True, "skills": [item["name"] for item in skills]}

    @router.get("/api/admin/skills")
    async def list_skills(_: str = Depends(require_admin)) -> dict[str, Any]:
        return {
            "items": get_runtime().catalog.list_skills(include_body=True),
        }

    @router.put("/api/admin/skills/{name}")
    async def upsert_skill(
        name: str,
        payload: SkillUpdate,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        try:
            skill = runtime.catalog.upsert_skill(
                name,
                payload.description,
                payload.body,
            )
        except CatalogError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        runtime.diagnostics.record_event(
            None,
            "info",
            "skills",
            f"Skill 已保存：{name}",
        )
        await runtime.text_agent.reload()
        return {"ok": True, "item": skill, "effective": "next_pi_session"}

    @router.delete("/api/admin/skills/{name}")
    async def delete_skill(
        name: str,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        runtime = get_runtime()
        if not runtime.catalog.delete_skill(name):
            raise HTTPException(status_code=404, detail="只能删除后台创建的 Skill")
        runtime.diagnostics.record_event(
            None,
            "warning",
            "skills",
            f"Skill 已删除：{name}",
        )
        await runtime.text_agent.reload()
        return {"ok": True, "effective": "next_pi_session"}

    @router.post("/api/admin/skills/{name}/enabled")
    async def toggle_skill(
        name: str,
        payload: EnabledUpdate,
        request: Request,
        _: str = Depends(require_admin),
    ) -> dict[str, Any]:
        require_action_header(request)
        try:
            item = get_runtime().catalog.set_skill_enabled(name, payload.enabled)
        except CatalogError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await get_runtime().text_agent.reload()
        return {"ok": True, "item": item, "effective": "next_pi_session"}

    return router
