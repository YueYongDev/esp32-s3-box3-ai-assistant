from __future__ import annotations

import json
import os
import re
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml


_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SKILL_NAME_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_KEEP_SECRET = "__KEEP_SECRET__"
_MASKED_SECRET = "••••••••"
_SECRET_KEYS = {
    "authorization",
    "bearertoken",
    "clientsecret",
    "password",
    "secret",
    "token",
}
_DEFAULT_MCP_SETTINGS: dict[str, Any] = {
    "toolPrefix": "mcp",
    "idleTimeout": 10,
    "requestTimeoutMs": 30000,
    "showStatusIcon": False,
    "hostConfigDiscovery": "off",
    "sampling": False,
    "elicitation": False,
    "outputGuard": True,
    "directTools": True,
}


class CatalogError(ValueError):
    pass


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _atomic_write_json(path: Path, value: Any) -> None:
    _atomic_write_text(
        path,
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


def _is_secret_key(key: str) -> bool:
    normalized = re.sub(r"[^a-z]", "", key.lower())
    return normalized in _SECRET_KEYS or normalized.endswith(("token", "secret", "password"))


def _mask_secrets(value: Any, parent_key: str = "") -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if _is_secret_key(key) and item not in ("", None):
                result[key] = _MASKED_SECRET
            elif parent_key.lower() in {"headers", "env"} and item not in ("", None):
                result[key] = _MASKED_SECRET
            else:
                result[key] = _mask_secrets(item, key)
        return result
    if isinstance(value, list):
        return [_mask_secrets(item, parent_key) for item in value]
    return value


def _merge_secrets(new_value: Any, old_value: Any, parent_key: str = "") -> Any:
    if isinstance(new_value, dict):
        previous = old_value if isinstance(old_value, dict) else {}
        result: dict[str, Any] = {}
        for key, item in new_value.items():
            old_item = previous.get(key)
            if isinstance(item, str) and item in {_KEEP_SECRET, _MASKED_SECRET} and (
                _is_secret_key(key) or parent_key.lower() in {"headers", "env"}
            ):
                if old_item is not None:
                    result[key] = old_item
                continue
            result[key] = _merge_secrets(item, old_item, key)
        return result
    if isinstance(new_value, list):
        return [_merge_secrets(item, None, parent_key) for item in new_value]
    return new_value


def _normalize_legacy_server(value: dict[str, Any]) -> dict[str, Any]:
    normalized = deepcopy(value)
    transport = normalized.pop("transport", None)
    if transport == "streamable_http" and "url" not in normalized:
        raise CatalogError("旧 MCP HTTP 配置缺少 url")
    if "exclude_tools" in normalized and "excludeTools" not in normalized:
        normalized["excludeTools"] = normalized.pop("exclude_tools")
    if "include_tools" in normalized and "includeTools" not in normalized:
        normalized["includeTools"] = normalized.pop("include_tools")
    return normalized


class AgentCatalog:
    """Authoritative, admin-editable Pi MCP and Agent Skills catalog."""

    def __init__(
        self,
        data_dir: Path,
        bundled_skills_dir: Path,
        legacy_mcp_servers_json: str = "{}",
    ):
        self.root = data_dir / "pi"
        self.mcp_path = self.root / ".mcp.json"
        self.skill_state_path = self.root / "skills-state.json"
        self.managed_skills_dir = self.root / "skills"
        self.bundled_skills_dir = bundled_skills_dir
        self._lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)
        self.managed_skills_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap_mcp(legacy_mcp_servers_json)
        self._bootstrap_skill_state()

    def _bootstrap_mcp(self, legacy_raw: str) -> None:
        if self.mcp_path.exists():
            config = self._read_mcp_config()
            changed = False
            for key, value in _DEFAULT_MCP_SETTINGS.items():
                if key not in config["settings"]:
                    config["settings"][key] = deepcopy(value)
                    changed = True
            if changed:
                _atomic_write_json(self.mcp_path, config)
            return
        try:
            legacy = json.loads(legacy_raw or "{}")
        except json.JSONDecodeError as exc:
            raise CatalogError("MCP_SERVERS_JSON 不是有效 JSON") from exc
        if not isinstance(legacy, dict):
            raise CatalogError("MCP_SERVERS_JSON 必须是 JSON 对象")
        servers = {}
        for name, value in legacy.items():
            if not isinstance(value, dict):
                raise CatalogError(f"MCP 服务 {name} 的配置必须是对象")
            servers[name] = _normalize_legacy_server(value)
        _atomic_write_json(
            self.mcp_path,
            {"settings": deepcopy(_DEFAULT_MCP_SETTINGS), "mcpServers": servers},
        )

    def _bootstrap_skill_state(self) -> None:
        if not self.skill_state_path.exists():
            _atomic_write_json(self.skill_state_path, {"enabled": {}})
        else:
            self._read_skill_state()

    def _read_mcp_config(self) -> dict[str, Any]:
        try:
            value = json.loads(self.mcp_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CatalogError("Pi MCP 配置无法读取或不是有效 JSON") from exc
        if not isinstance(value, dict):
            raise CatalogError("Pi MCP 配置必须是 JSON 对象")
        servers = value.get("mcpServers", {})
        settings = value.get("settings", {})
        if not isinstance(servers, dict) or not isinstance(settings, dict):
            raise CatalogError("Pi MCP 配置的 settings/mcpServers 必须是对象")
        return {"settings": settings, "mcpServers": servers}

    def _read_skill_state(self) -> dict[str, Any]:
        try:
            value = json.loads(self.skill_state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CatalogError("Skills 状态配置无法读取或不是有效 JSON") from exc
        if not isinstance(value, dict) or not isinstance(value.get("enabled", {}), dict):
            raise CatalogError("Skills 状态配置格式无效")
        return {"enabled": value.get("enabled", {})}

    @staticmethod
    def _validate_server(name: str, server: dict[str, Any]) -> dict[str, Any]:
        if not _NAME_PATTERN.fullmatch(name):
            raise CatalogError("MCP 名称只能包含小写字母、数字、下划线或连字符")
        if not isinstance(server, dict):
            raise CatalogError("MCP 服务配置必须是对象")
        transports = [
            key for key in ("command", "url", "socket") if server.get(key)
        ]
        if len(transports) != 1:
            raise CatalogError("MCP 服务必须且只能配置 command、url 或 socket 之一")
        if "command" in server and not isinstance(server["command"], str):
            raise CatalogError("MCP command 必须是字符串")
        if "url" in server and not str(server["url"]).startswith(("http://", "https://")):
            raise CatalogError("MCP url 必须使用 http:// 或 https://")
        for key in ("args", "directTools", "includeTools", "excludeTools"):
            if key in server and server[key] is not True and not isinstance(server[key], list):
                raise CatalogError(f"MCP {key} 必须是数组")
        lifecycle = server.get("lifecycle")
        if lifecycle not in {
            None,
            "lazy",
            "eager",
            "keep-alive",
            "lazy-keep-alive",
        }:
            raise CatalogError("不支持的 MCP lifecycle")
        return deepcopy(server)

    def mcp_config_path(self) -> Path:
        return self.mcp_path

    def list_mcp_servers(self, *, reveal_secrets: bool = False) -> dict[str, Any]:
        with self._lock:
            config = self._read_mcp_config()
        result = deepcopy(config)
        if not reveal_secrets:
            result = _mask_secrets(result)
        return result

    def upsert_mcp_server(self, name: str, server: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            config = self._read_mcp_config()
            old_server = config["mcpServers"].get(name, {})
            merged = _merge_secrets(server, old_server)
            config["mcpServers"][name] = self._validate_server(name, merged)
            _atomic_write_json(self.mcp_path, config)
            return _mask_secrets(config["mcpServers"][name])

    def delete_mcp_server(self, name: str) -> bool:
        with self._lock:
            config = self._read_mcp_config()
            existed = name in config["mcpServers"]
            config["mcpServers"].pop(name, None)
            if existed:
                _atomic_write_json(self.mcp_path, config)
            return existed

    def set_mcp_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            config = self._read_mcp_config()
            if name not in config["mcpServers"]:
                raise CatalogError("MCP 服务不存在")
            config["mcpServers"][name]["disabled"] = not enabled
            _atomic_write_json(self.mcp_path, config)
            return _mask_secrets(config["mcpServers"][name])

    def update_mcp_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        allowed = set(_DEFAULT_MCP_SETTINGS) | {
            "directTools",
            "disableProxyTool",
            "autoAuth",
            "samplingAutoApprove",
        }
        unknown = sorted(set(settings) - allowed)
        if unknown:
            raise CatalogError(f"不支持的 MCP 设置：{', '.join(unknown)}")
        with self._lock:
            config = self._read_mcp_config()
            config["settings"].update(deepcopy(settings))
            _atomic_write_json(self.mcp_path, config)
            return deepcopy(config["settings"])

    @staticmethod
    def _parse_skill(path: Path, source: str, enabled: bool) -> dict[str, Any] | None:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        metadata: dict[str, Any] = {}
        body = text
        if text.startswith("---\n"):
            end = text.find("\n---\n", 4)
            if end != -1:
                parsed = yaml.safe_load(text[4:end]) or {}
                if isinstance(parsed, dict):
                    metadata = parsed
                body = text[end + 5 :].strip()
        name = str(metadata.get("name") or path.parent.name).strip()
        if not name:
            return None
        return {
            "name": name,
            "description": str(metadata.get("description") or "").strip(),
            "body": body,
            "enabled": enabled,
            "source": source,
            "editable": source == "managed",
            "path": str(path),
        }

    def _scan_skills(self) -> dict[str, dict[str, Any]]:
        state = self._read_skill_state()["enabled"]
        skills: dict[str, dict[str, Any]] = {}
        for source, root in (
            ("bundled", self.bundled_skills_dir),
            ("managed", self.managed_skills_dir),
        ):
            if not root.exists():
                continue
            for path in sorted(root.glob("*/SKILL.md")):
                default_enabled = True
                candidate = self._parse_skill(
                    path,
                    source,
                    bool(state.get(path.parent.name, default_enabled)),
                )
                if candidate:
                    # Managed skills intentionally override bundled skills with
                    # the same public name.
                    skills[candidate["name"]] = candidate
        return skills

    def list_skills(self, *, include_body: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            skills = self._scan_skills()
        result = []
        for skill in sorted(skills.values(), key=lambda item: item["name"]):
            item = deepcopy(skill)
            if not include_body:
                item.pop("body", None)
            result.append(item)
        return result

    def upsert_skill(self, name: str, description: str, body: str) -> dict[str, Any]:
        name = name.strip()
        description = description.strip()
        body = body.strip()
        if not _SKILL_NAME_PATTERN.fullmatch(name):
            raise CatalogError("Skill 名称只能使用小写字母、数字和单连字符")
        if not description:
            raise CatalogError("Skill description 不能为空")
        if not body:
            raise CatalogError("Skill 内容不能为空")
        path = self.managed_skills_dir / name / "SKILL.md"
        document = (
            "---\n"
            f"name: {json.dumps(name, ensure_ascii=False)}\n"
            f"description: {json.dumps(description, ensure_ascii=False)}\n"
            "---\n\n"
            f"{body}\n"
        )
        with self._lock:
            _atomic_write_text(path, document)
            state = self._read_skill_state()
            state["enabled"][name] = True
            _atomic_write_json(self.skill_state_path, state)
            result = self._parse_skill(path, "managed", True)
        assert result is not None
        return result

    def delete_skill(self, name: str) -> bool:
        if not _SKILL_NAME_PATTERN.fullmatch(name):
            return False
        path = self.managed_skills_dir / name / "SKILL.md"
        with self._lock:
            if not path.exists():
                return False
            path.unlink()
            try:
                path.parent.rmdir()
            except OSError:
                pass
            state = self._read_skill_state()
            state["enabled"].pop(name, None)
            _atomic_write_json(self.skill_state_path, state)
            return True

    def set_skill_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            skills = self._scan_skills()
            if name not in skills:
                raise CatalogError("Skill 不存在")
            state = self._read_skill_state()
            state["enabled"][name] = enabled
            _atomic_write_json(self.skill_state_path, state)
            result = deepcopy(skills[name])
            result["enabled"] = enabled
            return result

    def enabled_skill_paths(self) -> list[Path]:
        return [
            Path(skill["path"])
            for skill in self.list_skills(include_body=False)
            if skill["enabled"]
        ]
