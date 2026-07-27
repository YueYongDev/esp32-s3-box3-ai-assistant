# BOX-3 NAS Agent

BOX-3 NAS Agent 是 ESP32-S3-BOX-3 的家庭 NAS 后端。设备继续使用现有的
Qwen Realtime 风格 WebSocket 协议；NAS 负责 ASR、Agent、工具调用、TTS、
会话存储和管理后台。

当前架构的 Agent 核心已经切换到
[earendil-works/pi](https://github.com/earendil-works/pi)，不再由 Python
手写 Agent Loop 或 MCP 客户端：

```text
ESP32-S3-BOX-3
       │  Qwen-style WS / 16 kHz PCM
       ▼
FastAPI protocol adapter
       │
       ├── Pipecat: ASR → Pi text stream → TTS → 24 kHz PCM
       │
       └── Pi Coding Agent RPC
              ├── pi-mcp-adapter  → MCP servers / tools
              ├── Pi Agent Skills → bundled + admin-managed Skills
              └── pi-sandbox      → restrict Pi's local read tool
```

Python 只保留设备协议、音频流水线、后台 API 和持久化。模型上下文、Agent
回合、工具循环、MCP 调用和 Skill 加载由 Pi 负责。

## 产品能力

管理后台 `http://NAS_IP:8765/admin` 现在是完整的 Agent 控制台：

- 在浏览器里直接模拟 ESP 对话，使用与实体设备相同的 Pi、MCP 和 Skills。
- 在统一会话页查看真实 ESP 与后台模拟器的完整对话。
- 新增、编辑、启停和删除 stdio、HTTP/SSE、Unix Socket MCP 服务。
- 新建、编辑、启停和删除后台管理的 Agent Skills；内置 Skill 可查看和启停。
- 配置 ASR、Pi 使用的 LLM、TTS、音色和米家扫码认证。
- 查看 Pi、扩展、MCP、语音流水线与设备连接的诊断事件。

MCP/Skill/模型修改会安全回收已有 Pi RPC 子进程，并在下一次会话使用新配置。
敏感 Header、Token 和环境变量写入 NAS 数据卷后只返回掩码，不在页面回显。

## 运行要求

- 支持 Docker Compose 的 x86_64 或 arm64 NAS
- 建议至少 2 核 CPU、4 GB 内存
- 一个设备接入 Token 和一个独立的后台密码
- 真实模式需要 ASR、LLM 和 TTS API 凭证

镜像同时包含：

- Pi Coding Agent `0.82.1`
- `pi-mcp-adapter` `2.15.0`
- `pi-sandbox` `0.4.3`
- Node.js `22.19`
- Pipecat `1.5.x`

## 1. Mock 模式启动

```bash
cp .env.example .env
```

至少修改：

```dotenv
MOCK_MODE=true
AGENT_PORT=8765
DEVICE_TOKEN=sk-一段随机字符串
ADMIN_PASSWORD=另一段随机字符串
```

当前 ESP 固件校验设备 Token 的 `sk-` 前缀。这个 Token 只用于 ESP 到 NAS
的认证，不是模型 API Key。

启动并检查：

```bash
docker compose up -d --build
docker compose logs -f box3-agent
curl http://NAS_IP:8765/healthz
```

Mock 模式的健康检查类似：

```json
{
  "status": "ok",
  "mock_mode": true,
  "agent_engine": "Mock Pi Agent",
  "agent_version": "mock",
  "skills": ["mijia-device-manager", "morning-briefing"],
  "mcp_servers": ["mijia"]
}
```

打开 `http://NAS_IP:8765/admin`，使用 `.env` 中的 `ADMIN_USERNAME` 和
`ADMIN_PASSWORD` 登录。未配置 `ADMIN_PASSWORD` 时会回退使用
`DEVICE_TOKEN`。登录状态保存在 24 小时有效的 HttpOnly 签名 Cookie 中。

Mock 模式适合验证：

- 容器、管理后台和登录是否正常
- ESP Token 与 WebSocket 协议是否正常
- ESP 上传与 24 kHz PCM 播放是否正常
- 后台模拟器、会话存储、MCP/Skills CRUD 是否正常

## 2. 配置真实模型

可直接在管理后台“模型与语音”页填写，也可以先在 `.env` 中配置：

```dotenv
MOCK_MODE=false

DASHSCOPE_API_KEY=sk-你的阿里百炼Key

ASR_PROVIDER=aliyun_model_studio
ASR_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
ASR_MODEL=qwen3-asr-flash
ASR_LANGUAGE=zh
ASR_ENABLE_ITN=true

LLM_BASE_URL=https://api.deepseek.com
LLM_API_KEY=sk-你的DeepSeekKey
LLM_MODEL=deepseek-v4-flash

TTS_PROVIDER=aliyun_model_studio
TTS_BASE_URL=https://dashscope.aliyuncs.com/api/v1
TTS_MODEL=qwen3-tts-flash
TTS_VOICE=Cherry
TTS_LANGUAGE_TYPE=Chinese
```

Pi Runtime 会在数据卷中生成自定义 OpenAI-compatible provider 配置，并通过
环境变量把 LLM Key 传给 Pi；生成的 `models.json` 不包含密钥正文。

ASR 和 TTS 可共用 `DASHSCOPE_API_KEY`。需要不同凭证时填写
`ASR_API_KEY` 和 `TTS_API_KEY`。后台保存的配置位于
`/app/data/runtime-preferences.json`，优先级高于 `.env`，容器重建后保留。

音频路径为：

```text
BOX-3 16 kHz PCM
  → ASR
  → Pi RPC + Skills + MCP
  → 流式文本
  → TTS
  → NAS 归一化为 24 kHz / 16-bit / mono PCM
  → BOX-3 播放
```

## 3. 从后台管理 MCP

进入“`MCP 服务` → `添加 MCP`”，选择传输方式后填写：

- stdio：命令、逐行参数和逐行 `KEY=VALUE` 环境变量
- HTTP/SSE：URL 和逐行 `KEY=VALUE` Headers
- Unix Socket：Socket 路径
- Lifecycle：`lazy`、`eager`、`keep-alive` 或 `lazy-keep-alive`
- Direct Tools：`*` 表示全部注册为 Pi 一级工具，也可以填写逗号分隔白名单

默认设置启用 `directTools`，工具名称使用兼容旧提示词的
`mcp__<server>_<tool>` 形式。例如：

```text
mcp__mijia_list_devices
mcp__mijia_get_device_properties
mcp__mijia_set_device_property
```

配置由 `pi-mcp-adapter` 直接读取，保存于：

```text
/app/data/pi/.mcp.json
```

`.env` 中的 `MCP_SERVERS_JSON` 只用于数据卷首次初始化；此后以后台和
`.mcp.json` 为准。现有旧格式会自动迁移：

```dotenv
MCP_SERVERS_JSON={"mijia":{"transport":"stdio","command":"mijiaAPI","args":["mcp","-p","/app/data/mijia/auth.json"],"exclude_tools":["login","login_status"]}}
```

也可以配置远程服务：

```dotenv
MCP_SERVERS_JSON={"home-assistant":{"transport":"streamable_http","url":"http://home-assistant:8123/mcp","headers":{"Authorization":"Bearer your-token"}}}
```

后台不会回显 `Authorization`、Token、Password、Secret 或环境变量值；编辑时
保留掩码即可继续沿用旧值。

## 4. 从后台管理 Skills

进入“`Skills` → `新建 Skill`”，填写：

- 名称：小写字母、数字和单连字符
- 触发说明：告诉 Pi 何时需要使用
- 正文：标准 Markdown 工作流

后台创建的 Skill 保存于：

```text
/app/data/pi/skills/<skill-name>/SKILL.md
```

仓库自带的 Skill 位于：

```text
skills/<skill-name>/SKILL.md
```

格式与 Pi Agent Skills 一致：

```markdown
---
name: my-skill
description: 用户提出某类需求时使用。
---

# 执行流程

1. 先确认目标。
2. 调用匹配的 MCP 工具。
3. 只报告工具实际返回的结果。
```

Pi 通过原生 `--skill` 参数注册启用的 Skill，并在需要时使用受限 `read`
工具读取正文。`pi-sandbox` 将读取范围限制在 Agent 数据目录和已启用 Skill
文件；`bash`、`edit`、`write`、`grep`、`find`、`ls` 不会暴露给语音 Agent。

## 5. 对话模拟与会话记录

后台“对话模拟”直接调用当前 Pi Runtime，不经过 ASR/TTS，因此适合快速检查：

- 模型回答和系统提示词
- MCP 工具选择与工具执行轨迹
- Skills 是否触发
- 多轮 Pi 会话是否正常

“会话记录”把 `esp` 和 `admin_simulator` 两类会话放在同一时间线。每条会话
持久化用户/助手正文、时间、状态和工具元数据到：

```text
/app/data/diagnostics.sqlite3
```

这是用户明确要求的对话历史能力，因此消息正文始终保存在 NAS 本地。
`STORE_TRANSCRIPTS` 只控制是否把转写/回答额外复制到诊断事件详情中，不会关闭
会话消息存储。默认保留期由 `DIAGNOSTICS_RETENTION_DAYS=14` 控制。

## 6. 米家设备

镜像包含 `mijiaAPI 4.2.0`，默认作为 stdio MCP 启动。进入
“模型与语音 → 米家认证”，点击扫码登录并用米家 App 扫描二维码。认证文件只存于：

```text
/app/data/mijia/auth.json
```

内置 `mijia-device-manager` Skill 规定设备发现、属性查询、控制和高风险操作确认
流程。可对 BOX-3 说：

- “列出家里的米家设备”
- “打开客厅台灯”
- “把书房灯调到百分之五十”
- “运行晚安场景”

`mijiaAPI` 使用 GPL-3.0-or-later；分发包含它的镜像或衍生产品前，请确认相应
许可证义务。

## 7. ESP 配置与协议冒烟测试

ESP 的 NVS 配置：

- `Base_url`：`ws://NAS_IP:8765/api-ws/v1/realtime`
- `ChatGPT_key`：`.env` 中的 `DEVICE_TOKEN`

不要把云模型 Key 放在 ESP 上。

电脑端协议测试：

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
python scripts/ws_smoke_test.py \
  --url ws://NAS_IP:8765/api-ws/v1/realtime \
  --token sk-你的设备Token
```

成功后生成 `smoke-output.pcm`：

```bash
ffplay -f s16le -ar 24000 -ac 1 smoke-output.pcm
```

## 8. WSS

局域网首测可以使用 `ws://`。正式使用推荐配置可信域名和证书：

```dotenv
NAS_DOMAIN=agent.example.com
```

```bash
docker compose --profile tls up -d --build
```

设备改用：

```text
wss://agent.example.com/api-ws/v1/realtime
```

ESP 使用系统 CA bundle，不应为了自签名证书关闭 TLS 校验。

## 数据与安全边界

- 管理后台只通过局域网、VPN 或受保护的反向代理访问。
- `ADMIN_PASSWORD` 与 `DEVICE_TOKEN` 使用不同的随机值。
- `.env`、数据库、米家认证文件和 `/app/data/pi` 不提交 Git。
- Pi Agent 不暴露 Shell 和写文件工具；本地读取由 `pi-sandbox` 限定。
- MCP 自身仍拥有其配置赋予的权限；只接入可信服务并使用最小权限凭证。
- 门锁、安防、炉具、取暖器等高风险动作必须在 Skill 中要求二次确认。
- 容器默认只读、删除 Linux capabilities，并以非 root 用户运行。

依赖审计说明：Pi `0.82.1` 自带的嵌套 shrinkwrap 仍声明
`brace-expansion 5.0.7`，因此直接对源码树执行 `npm audit` 会报告对应的高危
DoS 条目。Docker 构建会把 Pi 子树内的实际运行版本替换为 `5.0.8` 并断言版本，
镜像不会使用 `5.0.7`。其余当前 npm 中等级条目来自 Pi 的可选 provider/MCP
依赖；其中 Windows 静态文件服务路径不在本项目的 Linux RPC 运行路径内。升级
Pi 或相关扩展时仍应重新执行审计和镜像内版本检查。

## 开发与验证

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
npm ci
pytest -q
node --check app/admin.js
docker compose build box3-agent
```

Python 测试覆盖 Pi RPC JSONL/流式文本/工具事件/中止和超时、MCP/Skills 配置、
会话消息存储、管理 API、Pipecat 音频桥接、协议和 Provider。管理后台还应使用
真实浏览器验证登录、导航、MCP/Skill 表单、模拟对话和会话查看。

## 当前限制

- ESP 仍采用本地 VAD 后整段上传，不是持续全双工音频。
- 后台模拟器当前以请求完成后一次性显示回答；ESP 的 TTS 路径仍消费 Pi 流式文本。
- MCP 服务的连接状态和工具缓存由 `pi-mcp-adapter` 管理；新服务第一次直接工具
  注册可能需要完成一次连接/调用以生成缓存。
- 容器预装 Node.js，但自定义 stdio MCP 所需的额外二进制或 npm 包仍需自行加入
  镜像，或改用独立容器的 HTTP MCP。
