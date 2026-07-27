# Changelog

本文件记录当前项目主线的重要变化。历史 ESP-BOX 示例的上游变更不在此重复列出。

## 0.2.0 - 2026-07-27

### 架构

- 新增可自托管的 `nas-agent`，设备与云模型凭证彻底解耦。
- Agent 核心切换为 Pi Coding Agent RPC，不再维护 Python Agent Loop。
- 使用 `pi-mcp-adapter` 直接承载 MCP 服务和工具调用。
- 使用 Pi 原生 Agent Skills，支持内置 Skill 与后台创建的 Skill。
- Pipecat 调整为 ASR、Pi 文本 Agent 和 TTS 的音频/帧编排层。

### NAS Agent

- 新增 Qwen Realtime 风格 WebSocket 兼容层和设备 Bearer Token 鉴权。
- 新增阿里百炼 ASR/TTS、OpenAI-compatible LLM 和 Mock 语音链路。
- 新增管理后台：运行状态、模型与音色、MCP、Skills、会话、诊断、米家扫码和对话模拟。
- 新增 SQLite 会话、消息、工具事件、阶段耗时和错误持久化。
- 新增 stdio、HTTP/SSE 和 Unix Socket MCP 配置管理及敏感字段掩码。
- 新增 Docker Compose、可选 Caddy TLS、只读文件系统、非 root 用户和最小权限配置。
- 固定 Pi、MCP adapter、sandbox、Python 和 Node 依赖版本。
- 在镜像构建中替换并校验 Pi 上游 shrinkwrap 中存在已知 DoS 风险的传递依赖。
- 添加 Python 单元测试、WebSocket 冒烟测试和 GitHub Actions。

### ESP32 固件

- `Base_url` 改为可配置的 NAS Agent WebSocket URL。
- `ChatGPT_key` 改为设备 Token；保留旧 NVS 键名以兼容现有配置。
- 删除不可达的旧 OpenAI 直连实现与组件依赖。
- 新增 24 kHz PCM 流式播放、长回答背压和响应超时恢复。
- 新增 30 秒免唤醒追问、播放尾音隔离和连续语音确认。
- 新增“退下吧”语音退出、回复页按钮退出和控制中心按钮退出。
- 新增 WebSocket 断开、音频队列、I2S 写入和用户取消后的待机恢复。
- 避免在串口日志中输出 Wi-Fi 密码、设备 Token 或 Agent URL。

### 文档

- 重写仓库首页、跨端架构说明、固件构建说明和 TinyUF2 配置说明。
- 明确当前主线目录、分区刷写风险、数据持久化和安全边界。

## 0.1.0 - 2026-07-23

- 在 ESP32-S3-BOX-3 上实现 Qwen Realtime 风格语音问答。
- 完成本地唤醒、中文界面、流式播放和基础多轮对话。
