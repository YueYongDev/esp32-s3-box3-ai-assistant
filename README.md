# ESP32-S3-BOX-3 AI Assistant

[![NAS Agent CI](https://github.com/YueYongDev/esp32-s3-box3-ai-assistant/actions/workflows/nas-agent-ci.yml/badge.svg)](https://github.com/YueYongDev/esp32-s3-box3-ai-assistant/actions/workflows/nas-agent-ci.yml)

一个面向 ESP32-S3-BOX-3 的完整桌面语音助手项目：设备负责本地唤醒、拾音、界面与播放，家庭 NAS 负责语音识别、Pi Agent、MCP 工具、Skills、语音合成和管理后台。

项目已经从“ESP32 直接连接单一云模型”演进为设备与 Agent 解耦的双端架构。云模型密钥只保存在 NAS；设备仅保存 Wi-Fi、NAS 地址和设备 Token。

## 当前能力

### ESP32-S3-BOX-3 固件

- `Hi ESP` 本地 WakeNet 唤醒与中文本地 VAD
- 16 kHz PCM 录音，Qwen Realtime 风格 WebSocket 协议
- 24 kHz PCM 流式播放和回答文本同步显示
- 30 秒免唤醒连续追问
- 播放尾音隔离，降低扬声器回声导致的误触发
- 语音“退下吧”或屏幕按钮结束会话
- 连接异常、播放失败和超时后的自动恢复
- TinyUF2 `CONFIG.INI` 配置 Wi-Fi、Agent 地址和设备 Token

### NAS Agent

- [Pi Coding Agent](https://github.com/earendil-works/pi) 原生 RPC Runtime
- `pi-mcp-adapter` 接入 stdio、HTTP/SSE 和 Unix Socket MCP
- Pi 原生 Agent Skills，支持内置与后台自定义 Skill
- Pipecat 串联 ASR、Pi 文本 Agent 和 TTS
- 阿里百炼 ASR/TTS 与 OpenAI-compatible LLM
- ESP 设备鉴权、Qwen 风格协议兼容层和 WSS
- 会话、消息、工具调用、耗时和错误诊断
- Web 管理后台：模型、音色、MCP、Skills、米家扫码和对话模拟
- Docker Compose 部署、只读容器、非 root 用户和最小 Linux 权限

## 系统架构

```mermaid
flowchart LR
    ESP["ESP32-S3-BOX-3<br/>WakeNet · VAD · LVGL"] -->|"16 kHz PCM<br/>Qwen-style WS"| GW["FastAPI 协议网关"]
    GW --> ASR["ASR"]
    ASR --> PIPE["Pipecat 流水线"]
    PIPE --> PI["Pi Coding Agent RPC"]
    PI --> LLM["OpenAI-compatible LLM"]
    PI --> MCP["pi-mcp-adapter<br/>MCP Servers"]
    PI --> SKILL["Pi Agent Skills"]
    PI --> TTS["TTS"]
    TTS -->|"24 kHz PCM"| GW
    GW --> ESP
    ADMIN["Web 管理后台"] --> GW
    GW --> DB["SQLite 会话与诊断"]
```

Python 不再手写 Agent Loop、工具循环或 MCP 客户端。Python 层只负责设备协议、音频流水线、管理 API 与持久化；模型上下文、Agent 回合、MCP 调用和 Skill 加载由 Pi 负责。

详细设计见 [AI_ASSISTANT.md](AI_ASSISTANT.md)；NAS 部署和后台使用见 [nas-agent/README.md](nas-agent/README.md)。

## 仓库结构

```text
.
├── components/                    # ESP-BOX BSP 与硬件组件
├── examples/
│   ├── chatgpt_demo/              # 当前桌面助手固件
│   │   ├── factory_nvs/           # TinyUF2 配置应用
│   │   └── main/                  # 唤醒、录音、WS、UI 与播放
│   └── ...                        # 上游/历史 ESP-BOX 示例
├── nas-agent/                     # Pi 驱动的 NAS Agent 与管理后台
├── 离线刷机固件/                   # 历史离线刷机与出厂资料
├── AI_ASSISTANT.md                # 跨端架构和协议说明
└── CHANGELOG.md                   # 项目变更记录
```

`examples/chatgpt_demo` 与 `nas-agent` 是当前主线。其余示例和离线刷机目录保留原项目用途，不代表都已迁移到 NAS Agent 架构。

## 快速开始

### 1. 启动 NAS Agent

先用 Mock 模式验证容器、后台和设备音频链路，不消耗云端 API：

```bash
cd nas-agent
cp .env.example .env
```

至少修改以下两项：

```dotenv
DEVICE_TOKEN=sk-请替换为随机设备Token
ADMIN_PASSWORD=请替换为独立后台密码
```

启动：

```bash
docker compose up -d --build
curl http://127.0.0.1:8765/healthz
```

管理后台地址：`http://NAS_IP:8765/admin`。

真实模式、模型、MCP、Skills、米家和 TLS 配置请继续阅读 [NAS Agent 部署文档](nas-agent/README.md)。

### 2. 配置设备

设备 NVS 中使用以下值：

```ini
[configuration]
ssid=YOUR_WIFI_NAME
password=YOUR_WIFI_PASSWORD
ChatGPT_key=sk-YOUR_DEVICE_TOKEN
Base_url=ws://NAS_IP:8765/api-ws/v1/realtime
```

`ChatGPT_key` 是为了兼容旧固件保留的 NVS 键名，它现在存放 NAS 设备 Token，不是云模型 API Key。配置方法见 [factory_nvs/README.md](examples/chatgpt_demo/factory_nvs/README.md)。

### 3. 构建固件

当前验证环境：

- ESP-IDF `v5.2.2`
- ESP32-S3-BOX-3
- 16 MB Flash

```bash
source /path/to/esp-idf-v5.2.2/export.sh

cd examples/chatgpt_demo/factory_nvs
idf.py -B build build

cd ..
idf.py -B build-idf522 build
```

如果设备已经保留正确的原厂分区表、NVS、UI 资源和语音模型，日常更新建议只刷应用分区：

```bash
python -m esptool \
  --chip esp32s3 \
  --port /dev/cu.usbmodemXXXX \
  --baud 460800 \
  --before default_reset \
  --after hard_reset \
  write_flash 0x10000 build-idf522/chatgpt_demo.bin
```

不要在不了解当前分区布局时直接全量刷写；这可能覆盖设备已有的 NVS、资源或语音模型。完整刷写流程见 [固件文档](examples/chatgpt_demo/README.md)。

## 开发与验证

NAS Agent：

```bash
cd nas-agent
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
npm ci
pytest -q
node --check app/admin.js
docker compose config
docker compose build box3-agent
```

固件：

```bash
source /path/to/esp-idf-v5.2.2/export.sh
idf.py -C examples/chatgpt_demo -B build-idf522 build
```

每次提交还会通过 GitHub Actions 执行 NAS Agent 的 Python 测试、Python 编译检查、前端 JavaScript 语法检查和 Compose 配置校验。

## 安全边界

- `.env`、API Key、Wi-Fi 密码、SQLite 数据库和米家认证文件不会提交到 Git。
- ESP 仅保存随机设备 Token；ASR、LLM、TTS 和 MCP 凭证留在 NAS。
- Pi 不暴露 Shell 和写文件工具，本地读取由 `pi-sandbox` 限定。
- MCP 服务拥有其自身被授予的权限，应使用最小权限凭证。
- 门锁、安防、炉具等高风险动作应在 Skill 中要求用户二次确认。
- 公网访问必须使用可信 TLS，并在反向代理或 VPN 后保护管理后台。

## 项目状态

当前主线版本为 `0.2.0`。NAS Agent 已完成单元测试、Mock 协议测试、管理后台浏览器验证和容器构建；固件仍以 ESP32-S3-BOX-3 与 ESP-IDF 5.2.2 为主要验证目标。

已知限制：

- 设备使用本地 VAD 后整段上传，并非持续全双工音频。
- 管理后台模拟器在请求完成后一次性显示回答；实体设备仍消费流式文本和音频。
- 自定义 stdio MCP 所需的额外可执行文件需要加入镜像，或改用独立 HTTP MCP 容器。
- 仓库包含不同来源的历史 ESP-BOX 示例和组件；各目录继续遵循其文件头或目录内许可证。发布包含 `mijiaAPI` 的镜像前，请确认其 GPL-3.0-or-later 义务。

## 变更记录

本次架构升级和后续版本记录见 [CHANGELOG.md](CHANGELOG.md)。
