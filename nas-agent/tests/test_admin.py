from app.admin import (
    ADMIN_SESSION_SECONDS,
    _issue_admin_session,
    _validate_admin_session,
    create_admin_router,
)
from app.agent_catalog import AgentCatalog
from app.diagnostics import DiagnosticsStore
from app.pi_rpc_runtime import MockTextAgent
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pathlib import Path
from types import SimpleNamespace


def test_admin_session_is_signed_and_expires():
    token = _issue_admin_session("yueyong", "secret", now=1000)

    assert _validate_admin_session(token, "yueyong", "secret", now=1001)
    assert not _validate_admin_session(token, "yueyong", "wrong", now=1001)
    assert not _validate_admin_session(token, "other", "secret", now=1001)
    assert not _validate_admin_session(
        token,
        "yueyong",
        "secret",
        now=1000 + ADMIN_SESSION_SECONDS,
    )


def test_admin_session_rejects_tampering():
    token = _issue_admin_session("yueyong", "secret", now=1000)
    payload, signature = token.split(".", 1)
    tampered = ("A" if payload[0] != "A" else "B") + payload[1:]

    assert not _validate_admin_session(
        f"{tampered}.{signature}",
        "yueyong",
        "secret",
        now=1001,
    )


def _admin_client(tmp_path: Path) -> tuple[TestClient, SimpleNamespace]:
    skills = tmp_path / "bundled-skills"
    bundled = skills / "bundled"
    bundled.mkdir(parents=True)
    (bundled / "SKILL.md").write_text(
        "---\nname: bundled\ndescription: Bundled skill.\n---\n\n# Bundled",
        encoding="utf-8",
    )
    settings = SimpleNamespace(
        admin_username="admin",
        effective_admin_password="secret",
    )
    runtime = SimpleNamespace(
        settings=settings,
        catalog=AgentCatalog(tmp_path / "data", skills),
        diagnostics=DiagnosticsStore(tmp_path / "data"),
        text_agent=MockTextAgent(),
    )
    app = FastAPI()
    app.include_router(create_admin_router(lambda: runtime, 0))
    client = TestClient(app)
    client.cookies.set(
        "box3_admin_session",
        _issue_admin_session("admin", "secret"),
    )
    return client, runtime


def test_admin_manages_mcp_skills_and_simulated_conversation(tmp_path: Path):
    client, runtime = _admin_client(tmp_path)
    action = {"x-admin-action": "box3-dashboard"}

    response = client.put(
        "/api/admin/mcp/mijia",
        headers=action,
        json={
            "config": {
                "command": "mijiaAPI",
                "args": ["mcp"],
                "directTools": ["list_devices"],
                "excludeTools": ["login"],
            }
        },
    )
    assert response.status_code == 200
    assert client.get("/api/admin/mcp").json()["mcpServers"]["mijia"][
        "directTools"
    ] == ["list_devices"]

    response = client.put(
        "/api/admin/skills/home-control",
        headers=action,
        json={
            "description": "Control home devices.",
            "body": "# Home control\n\nUse direct MCP tools.",
        },
    )
    assert response.status_code == 200
    assert {
        item["name"] for item in client.get("/api/admin/skills").json()["items"]
    } == {"bundled", "home-control"}

    response = client.post(
        "/api/admin/simulator/messages",
        headers=action,
        json={"message": "你好"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["answer"] == "NAS Agent 模拟回复，语音链路正常。"
    detail = client.get(f"/api/admin/sessions/{payload['session_id']}").json()
    assert detail["item"]["source"] == "admin_simulator"
    assert [item["role"] for item in detail["messages"]] == [
        "user",
        "assistant",
    ]

    runtime.diagnostics.close()


def test_admin_rejects_catalog_mutation_without_action_header(tmp_path: Path):
    client, runtime = _admin_client(tmp_path)

    response = client.put(
        "/api/admin/mcp/server",
        json={"config": {"command": "example"}},
    )

    assert response.status_code == 403
    runtime.diagnostics.close()


def test_admin_page_loads_external_assets_under_csp(tmp_path: Path):
    client, runtime = _admin_client(tmp_path)

    page = client.get("/admin")
    stylesheet = client.get("/admin/assets/admin.css")
    script = client.get("/admin/assets/admin.js")

    assert page.status_code == 200
    assert "style-src 'self'" in page.headers["content-security-policy"]
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert stylesheet.status_code == 200
    assert stylesheet.headers["content-type"].startswith("text/css")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("application/javascript")
    runtime.diagnostics.close()
