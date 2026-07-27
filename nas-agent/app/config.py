from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "BOX-3 NAS Agent"
    log_level: str = "INFO"
    mock_mode: bool = False
    device_token: str = ""
    allow_unauthenticated_lan: bool = False
    max_audio_bytes: int = 4 * 1024 * 1024
    session_history_messages: int = 12
    pipeline_timeout_seconds: float = 360
    data_dir: Path = Field(default=Path("/app/data"))
    admin_username: str = "admin"
    admin_password: str = ""
    store_transcripts: bool = False
    diagnostics_retention_days: int = 14

    # ASR and TTS can share one DashScope key. Provider-specific API keys take
    # precedence so a mixed-provider deployment remains possible.
    dashscope_api_key: str = ""

    asr_provider: Literal["aliyun_model_studio", "openai_compatible"] = (
        "aliyun_model_studio"
    )
    asr_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    asr_api_key: str = ""
    asr_model: str = "qwen3-asr-flash"
    asr_language: str = "zh"
    asr_enable_itn: bool = True
    asr_timeout_seconds: float = 90

    llm_base_url: str = "https://api.deepseek.com"
    llm_api_key: str = ""
    llm_model: str = "deepseek-v4-flash"
    llm_timeout_seconds: float = 120

    tts_provider: Literal["aliyun_model_studio", "openai_compatible"] = (
        "aliyun_model_studio"
    )
    tts_base_url: str = "https://dashscope.aliyuncs.com/api/v1"
    tts_api_key: str = ""
    tts_model: str = "qwen3-tts-flash"
    tts_voice: str = "Cherry"
    tts_language_type: str = "Chinese"
    tts_response_format: str = "pcm"
    tts_timeout_seconds: float = 120
    tts_chunk_bytes: int = 16384
    tts_max_chars_per_request: int = 550
    tts_max_download_bytes: int = 16 * 1024 * 1024

    system_prompt: str = (
        "你是运行在用户家庭 NAS 上的中文桌面语音助手。回答自然、简洁、适合朗读。"
        "需要实时信息或执行动作时优先使用可用工具；不得声称已执行未实际调用的工具。"
        "默认最多三句话，除非用户明确要求详细说明。"
    )
    skills_dir: Path = Field(default=Path("/app/skills"))
    mcp_servers_json: str = "{}"
    pi_command: str = "/app/node_modules/.bin/pi"
    pi_provider: str = "box3"
    pi_version: str = "0.82.1"
    pi_mcp_extension: str = "/app/node_modules/pi-mcp-adapter/index.ts"
    pi_sandbox_extension: str = "/app/node_modules/pi-sandbox/index.ts"

    @property
    def effective_admin_password(self) -> str:
        return self.admin_password or self.device_token

    @property
    def effective_asr_api_key(self) -> str:
        if self.asr_api_key:
            return self.asr_api_key
        if self.asr_provider == "aliyun_model_studio":
            return self.dashscope_api_key
        return ""

    @property
    def effective_tts_api_key(self) -> str:
        if self.tts_api_key:
            return self.tts_api_key
        if self.tts_provider == "aliyun_model_studio":
            return self.dashscope_api_key
        return ""

    @model_validator(mode="after")
    def validate_runtime_configuration(self) -> "Settings":
        if not self.device_token and not self.allow_unauthenticated_lan:
            raise ValueError(
                "Set DEVICE_TOKEN, or explicitly set "
                "ALLOW_UNAUTHENTICATED_LAN=true for an isolated test LAN"
            )
        if self.mock_mode:
            return self
        if self.tts_max_chars_per_request < 1:
            raise ValueError("TTS_MAX_CHARS_PER_REQUEST must be positive")
        if self.tts_chunk_bytes < 2:
            raise ValueError("TTS_CHUNK_BYTES must be at least 2")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
