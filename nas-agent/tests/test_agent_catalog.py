from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agent_catalog import AgentCatalog, CatalogError


def _catalog(tmp_path: Path) -> AgentCatalog:
    bundled = tmp_path / "bundled"
    skill_dir = bundled / "morning-briefing"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: morning-briefing\n"
        "description: Generate a briefing.\n"
        "---\n\n"
        "# Briefing\n\nUse weather tools.",
        encoding="utf-8",
    )
    return AgentCatalog(
        tmp_path / "data",
        bundled,
        json.dumps(
            {
                "mijia": {
                    "transport": "stdio",
                    "command": "mijiaAPI",
                    "args": ["mcp"],
                    "exclude_tools": ["login"],
                }
            }
        ),
    )


def test_catalog_migrates_legacy_mcp_and_masks_secrets(tmp_path: Path):
    catalog = _catalog(tmp_path)

    config = catalog.list_mcp_servers()

    assert config["settings"]["toolPrefix"] == "mcp"
    assert config["settings"]["directTools"] is True
    assert config["mcpServers"]["mijia"]["command"] == "mijiaAPI"
    assert config["mcpServers"]["mijia"]["excludeTools"] == ["login"]
    assert "transport" not in config["mcpServers"]["mijia"]

    saved = catalog.upsert_mcp_server(
        "home-assistant",
        {
            "url": "http://home-assistant:8123/mcp",
            "headers": {"Authorization": "Bearer secret"},
            "lifecycle": "lazy-keep-alive",
        },
    )
    assert saved["headers"]["Authorization"] == "••••••••"

    catalog.upsert_mcp_server(
        "home-assistant",
        {
            "url": "http://home-assistant:8123/mcp",
            "headers": {"Authorization": "__KEEP_SECRET__"},
        },
    )
    raw = catalog.list_mcp_servers(reveal_secrets=True)
    assert raw["mcpServers"]["home-assistant"]["headers"]["Authorization"] == (
        "Bearer secret"
    )


def test_catalog_validates_mcp_transport_and_can_toggle(tmp_path: Path):
    catalog = _catalog(tmp_path)

    with pytest.raises(CatalogError, match="只能配置"):
        catalog.upsert_mcp_server(
            "broken",
            {"command": "server", "url": "https://example.com/mcp"},
        )

    disabled = catalog.set_mcp_enabled("mijia", False)
    assert disabled["disabled"] is True
    assert catalog.delete_mcp_server("mijia")
    assert not catalog.delete_mcp_server("mijia")


def test_catalog_manages_and_overrides_skills(tmp_path: Path):
    catalog = _catalog(tmp_path)

    bundled = catalog.list_skills()
    assert bundled == [
        {
            "name": "morning-briefing",
            "description": "Generate a briefing.",
            "enabled": True,
            "source": "bundled",
            "editable": False,
            "path": str(
                tmp_path / "bundled" / "morning-briefing" / "SKILL.md"
            ),
        }
    ]

    managed = catalog.upsert_skill(
        "morning-briefing",
        "A managed briefing.",
        "# Managed\n\nUse direct MCP tools.",
    )
    assert managed["source"] == "managed"
    assert catalog.list_skills(include_body=True)[0]["body"].startswith("# Managed")

    disabled = catalog.set_skill_enabled("morning-briefing", False)
    assert disabled["enabled"] is False
    assert catalog.enabled_skill_paths() == []
    assert catalog.delete_skill("morning-briefing")
    assert catalog.list_skills()[0]["source"] == "bundled"


def test_catalog_rejects_skill_path_traversal(tmp_path: Path):
    catalog = _catalog(tmp_path)

    with pytest.raises(CatalogError, match="名称"):
        catalog.upsert_skill("../escape", "Bad", "Do not write.")


def test_catalog_adds_new_default_settings_without_overwriting_existing(
    tmp_path: Path,
):
    data = tmp_path / "data"
    root = data / "pi"
    root.mkdir(parents=True)
    (root / ".mcp.json").write_text(
        json.dumps(
            {
                "settings": {"toolPrefix": "short", "directTools": False},
                "mcpServers": {},
            }
        ),
        encoding="utf-8",
    )

    catalog = AgentCatalog(data, tmp_path / "skills")
    settings = catalog.list_mcp_servers()["settings"]

    assert settings["toolPrefix"] == "short"
    assert settings["directTools"] is False
    assert settings["outputGuard"] is True
