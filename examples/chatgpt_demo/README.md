# ESP32-S3-BOX-3 桌面语音助手固件

这是项目当前使用的设备端应用。它保留 ESP-BOX 的本地唤醒、音频和 LVGL 能力，通过 Qwen Realtime 风格 WebSocket 连接仓库中的 [NAS Agent](../../nas-agent/README.md)。

## 支持范围

| 硬件 | 状态 |
| --- | --- |
| ESP32-S3-BOX-3 | 当前主要验证目标 |
| ESP32-S3-BOX / BOX-Lite | 继承上游 BSP，未完成当前 Agent 流程的持续验证 |

已验证开发环境为 ESP-IDF `v5.2.2`、ESP32-S3-BOX-3、16 MB Flash。

## 工作方式

```text
Hi ESP / 本地唤醒
  → AFE + VAD 采集 16 kHz PCM
  → NAS Agent WebSocket
  → 回答文本同步到 LVGL
  → 24 kHz PCM 流式播放
  → 30 秒免唤醒追问
```

设备只保存：

- Wi-Fi SSID
- Wi-Fi 密码
- NAS Agent 设备 Token
- NAS Agent WebSocket URL

ASR、LLM、TTS 和 MCP 凭证全部保存在 NAS。

## 先构建配置应用

主工程构建时需要 `factory_nvs/build/factory_nvs.bin`。先执行：

```bash
source /path/to/esp-idf-v5.2.2/export.sh
cd factory_nvs
idf.py -B build build
```

配置与 TinyUF2 使用方法见 [factory_nvs/README.md](factory_nvs/README.md)。

## 构建主应用

```bash
cd ..
idf.py -B build-idf522 build
```

如需重新选择硬件配置：

```bash
idf.py -B build-idf522 menuconfig
```

## 刷写

对于已保留正确原厂分区、NVS、UI 资源和语音模型的开发板，日常更新建议只写应用分区：

```bash
python -m esptool \
  --chip esp32s3 \
  --port /dev/cu.usbmodemXXXX \
  --baud 460800 \
  --before default_reset \
  --after hard_reset \
  write_flash 0x10000 build-idf522/chatgpt_demo.bin
```

不要在不了解设备现有分区布局时直接运行全量 `idf.py flash`。全量刷写可能覆盖 NVS、UI 资源或语音模型。

当前仓库 `partitions.csv` 中的语音模型分区位于 `0xa10000`。只有明确需要更新模型时才单独写入：

```bash
python -m esptool \
  --chip esp32s3 \
  --port /dev/cu.usbmodemXXXX \
  write_flash 0xa10000 build-idf522/srmodels/srmodels.bin
```

## 设备配置

设备端目标配置：

```ini
[configuration]
ssid=YOUR_WIFI_NAME
password=YOUR_WIFI_PASSWORD
ChatGPT_key=sk-YOUR_DEVICE_TOKEN
Base_url=ws://NAS_IP:8765/api-ws/v1/realtime
```

`ChatGPT_key` 只是兼容旧版本的 NVS 键名。当前值是 NAS Agent 的设备 Token，不是 OpenAI 或其他云厂商 API Key。

## 交互

- 说“Hi ESP”唤醒。
- 提问后等待回答；回答结束后 30 秒内可直接追问。
- 说“退下吧”或点击回复页/控制中心的“结束对话”返回待机。
- 网络、响应、播放或超时异常会自动清理当前会话并恢复 WakeNet。

## 关键源码

| 文件 | 职责 |
| --- | --- |
| `main/app/app_sr.c` | WakeNet、VAD、录音、追问窗口 |
| `main/app/qwen_realtime.c` | Agent WebSocket 协议 |
| `main/main.c` | 会话、上传、播放、超时恢复 |
| `main/app/app_ui_ctrl.c` | LVGL 助手界面 |
| `main/settings/settings.c` | NVS 配置读取 |

## 常见问题

1. `factory_nvs.bin` 不存在：先在 `factory_nvs` 目录完成构建，并保持硬件配置一致。
2. `esp-sr` 组件校验异常：删除对应构建目录后重新配置，不要修改已下载组件源码。
3. WebSocket 鉴权失败：确认设备 Token 与 NAS `.env` 的 `DEVICE_TOKEN` 完全一致，并保留 `sk-` 前缀。
4. 局域网可连但 WSS 不可连：ESP 使用系统 CA bundle，证书必须由可信 CA 签发，不能使用未受信任的自签名证书。
5. 设备不断自问自答：确认使用当前固件的播放尾音隔离与追问 VAD 逻辑，并降低音量或增大设备与反射面的距离进行排查。
