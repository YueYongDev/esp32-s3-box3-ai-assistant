# ESP32-S3-BOX-3 AI Assistant 架构说明

本文描述当前主线 `examples/chatgpt_demo + nas-agent` 的职责、协议、数据流和安全边界。部署步骤以 [nas-agent/README.md](nas-agent/README.md) 为准。

## 1. 设计目标

项目把资源受限的 ESP32 设备与可持续演进的 Agent Runtime 分开：

- ESP32 专注确定性的实时能力：本地唤醒、VAD、录音、显示和音频播放。
- NAS 统一保管模型与家庭服务凭证，并承载 ASR、Agent、工具、TTS 和管理面。
- 设备协议保持稳定，模型、MCP 和 Skills 可以在后台更新而不重新编译固件。
- Agent 能力直接复用 Pi 生态，不再维护自研 Python Agent Loop 和 MCP 客户端。

## 2. 运行时组件

### 2.1 ESP32 固件

主应用位于 `examples/chatgpt_demo`：

- `main/app/app_sr.c`：WakeNet、中文 MultiNet 辅助唤醒、VAD、追问窗口和录音控制。
- `main/app/qwen_realtime.c`：Qwen Realtime 风格 WebSocket 客户端。
- `main/main.c`：会话状态、音频上传/播放、超时恢复和 UI 协调。
- `main/app/app_ui_ctrl.c`：桌面助手界面、回复面板和退出按钮。
- `main/settings/`：从 NVS 读取 Wi-Fi、设备 Token 和 Agent URL。
- `factory_nvs/`：通过 TinyUF2 `CONFIG.INI` 修改配置。

设备不保存 ASR、LLM、TTS 或 MCP 的真实凭证。

### 2.2 NAS 协议层

`nas-agent/app/main.py` 提供：

- `/api-ws/v1/realtime` 和 `/v1/realtime` WebSocket；
- Bearer 设备 Token 鉴权；
- Qwen 风格事件解析、音频缓冲和响应取消；
- 16 kHz PCM 输入与 24 kHz PCM 输出；
- `/healthz` 健康检查；
- 管理路由和静态后台。

兼容层让现有 ESP 固件无需了解 Pi 或 Pipecat 的内部协议。

### 2.3 语音流水线

`nas-agent/app/pipecat_runtime.py` 使用 Pipecat 组织一次语音回合：

```text
16 kHz PCM
  → ASR Service
  → 转写文本
  → Pi Text Agent
  → 回答文本分段
  → TTS Service
  → 24 kHz / 16-bit / mono PCM
```

Pipecat 在这里承担音频与帧的编排，不承担 Agent 工具循环。Agent 的上下文、LLM 回合、MCP 工具调用和 Skills 均由 Pi Runtime 负责。

### 2.4 Pi Agent Runtime

`nas-agent/app/pi_rpc_runtime.py` 为每个对话会话维护一个 Pi RPC 子进程：

- Pi Coding Agent `0.82.1`
- `pi-mcp-adapter` `2.15.0`
- `pi-sandbox` `0.4.3`
- 自定义 OpenAI-compatible provider
- 启用的内置/后台 Skills
- 流式文本和工具生命周期事件
- 中止、超时、会话关闭与配置热重载

Pi 的 `bash`、`edit`、`write`、`grep`、`find` 和 `ls` 工具不会暴露给语音 Agent。Skill 正文读取被限制在 Agent 数据目录和已启用 Skill 文件。

### 2.5 MCP 与 Skills

`nas-agent/app/agent_catalog.py` 是 Pi 扩展配置的唯一管理入口：

- MCP 配置：`/app/data/pi/.mcp.json`
- 后台 Skill：`/app/data/pi/skills/<name>/SKILL.md`
- Skill 启停状态：`/app/data/pi/skills-state.json`
- 内置 Skill：`nas-agent/skills/<name>/SKILL.md`

后台对 Token、Authorization、Password、Secret、MCP Header 和环境变量进行掩码；编辑时可保留旧值。配置变化会回收现有 Pi RPC 会话，下次对话按新配置创建。

## 3. 一次语音回合

```mermaid
sequenceDiagram
    participant User as 用户
    participant ESP as ESP32-S3-BOX-3
    participant Gateway as NAS WebSocket
    participant ASR as ASR
    participant Pi as Pi Agent
    participant Tool as MCP/Skill
    participant TTS as TTS

    User->>ESP: Hi ESP + 问题
    ESP->>ESP: WakeNet / VAD / AFE
    ESP->>Gateway: input_audio_buffer.append
    ESP->>Gateway: input_audio_buffer.commit
    Gateway-->>ESP: input_audio_buffer.committed
    ESP->>Gateway: response.create
    Gateway->>ASR: 16 kHz PCM
    ASR-->>Gateway: 转写文本
    Gateway-->>ESP: transcription.completed
    Gateway->>Pi: prompt(session_id, text)
    opt 需要外部能力
        Pi->>Tool: MCP tool call / Skill
        Tool-->>Pi: 工具结果
    end
    Pi-->>Gateway: 流式回答文本
    Gateway-->>ESP: audio_transcript.delta
    Gateway->>TTS: 回答分段
    TTS-->>Gateway: 24 kHz PCM
    Gateway-->>ESP: response.audio.delta
    Gateway-->>ESP: response.done
    ESP->>ESP: 播放尾音隔离后开启 30 秒追问
```

设备主动发送 `response.cancel` 时，NAS 会取消当前流水线并中止对应 Pi 会话回合。

## 4. 会话和数据

`nas-agent/app/diagnostics.py` 使用 `/app/data/diagnostics.sqlite3`：

- 会话来源：`esp` 或 `admin_simulator`
- 用户与助手消息
- 工具事件和阶段耗时
- 连接、取消和错误诊断

会话正文是后台“会话记录”功能的数据源，因此始终保存在 NAS 本地。`STORE_TRANSCRIPTS` 仅控制是否把正文再复制到诊断事件详情，不会关闭消息表。默认保留期为 14 天。

模型后台配置写入 `/app/data/runtime-preferences.json`；米家登录状态写入 `/app/data/mijia/auth.json`。这些路径都位于 Docker 数据卷，不进入 Git。

## 5. 故障恢复

设备侧处理以下恢复路径：

- WebSocket 断开后重建会话；
- 响应或 I2S 写入超时后返回待机；
- 播放队列失败时清理未播放音频；
- 用户说“退下吧”或点击“结束对话”时取消响应；
- 回答结束后延迟重新打开麦克风，减少扬声器尾音误触发；
- 追问窗口无语音时恢复 WakeNet。

NAS 侧按会话隔离 Pi 子进程，断开设备时取消活动响应并关闭对应 Pi 会话。

## 6. 部署边界

推荐部署拓扑：

```text
ESP32 ──局域网/WSS──> Caddy 或可信反向代理 ──> box3-agent
                                                    ├── Pi Runtime
                                                    ├── MCP 服务
                                                    └── Docker 数据卷
```

- 局域网首次验证可用 `ws://`，正式环境使用可信域名和 `wss://`。
- 管理后台仅通过局域网、VPN 或受保护反向代理开放。
- `DEVICE_TOKEN` 与 `ADMIN_PASSWORD` 必须不同。
- MCP 凭证采用最小权限，高风险家庭设备动作要求二次确认。
- 容器默认只读、删除全部 Linux capabilities、启用 `no-new-privileges` 并以 UID 10001 运行。

## 7. 当前限制

- 本地 VAD 结束后才上传完整一轮音频，不是全双工语音。
- WebSocket 事件集合是项目所需的 Qwen 兼容子集，并非完整实现。
- Pi 会话保存在进程内；容器重启后会话消息仍在 SQLite，但 Pi 模型上下文重新开始。
- 后台修改模型配置后会回收 Pi 会话，正在进行的对话不保证延续。
- 设备固件当前主要验证 ESP-IDF 5.2.2 与 ESP32-S3-BOX-3。
