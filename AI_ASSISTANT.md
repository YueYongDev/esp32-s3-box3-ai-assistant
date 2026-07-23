# ESP32-S3-BOX-3 桌面 AI 助手

这是基于 ESP32-S3-BOX-3 官方示例改造的独立桌面语音助手项目。当前主要应用位于 `examples/chatgpt_demo`。

## 当前能力

- 原厂 WakeNet `Hi ESP` 本地唤醒
- Qwen3.5 Omni Realtime 中文语音问答
- 流式语音播放
- 联网搜索
- 同一 WebSocket 会话内的多轮上下文
- 回答后 15 秒免唤醒追问
- 播放尾音隔离，避免空录音循环
- “退下吧”退出连续对话
- 中文 LVGL 桌面助手界面
- GT911 触摸与 ST7789 屏幕适配
- Wi-Fi 与云端配置从设备 NVS 读取

## 开发环境

当前验证过的环境：

- ESP-IDF v5.2.2
- ESP32-S3-BOX-3
- 16 MB Flash
- Qwen WebSocket 模型：`qwen3.5-omni-plus-realtime`

构建：

```bash
source /path/to/esp-idf-v5.2.2/export.sh
cd examples/chatgpt_demo
idf.py -B build-idf522 build
```

## 重要：当前设备的刷写布局

现有开发板保留了原厂分区表和已经写入的 NVS、资源及语音模型。日常更新应用时只写应用分区：

```bash
python -m esptool \
  --chip esp32s3 \
  --port /dev/cu.usbmodem21101 \
  --baud 460800 \
  --before default_reset \
  --after hard_reset \
  write_flash 0x10000 build-idf522/chatgpt_demo.bin
```

不要直接执行全量 `idf.py flash` 覆盖当前设备，否则可能覆盖原厂分区表、NVS、UI 资源或模型分区。

当前设备上的语音模型分区位于 `0xb00000`。只有在明确更新模型时，才单独写入模型镜像：

```bash
python -m esptool --chip esp32s3 --port /dev/cu.usbmodem21101 \
  write_flash 0xb00000 build-idf522/srmodels/srmodels.bin
```

## 密钥与 Wi-Fi

仓库不保存 API Key、Wi-Fi 密码或生成后的 NVS 二进制文件。设备运行时从 NVS 读取这些配置。

不要把真实密钥写进源码或提交到 Git。需要重新配置设备时，应通过本地、未纳入版本控制的配置生成 NVS，或后续实现设备端配网页面。

## 下一步适合扩展的方向

- 自动熄屏与唤醒亮屏
- 本地计时器、闹钟和提醒
- 语音打断与“停止回答”
- 音量、亮度和连续对话时间持久化
- 极简桌面时钟、天气与日程
- OTA 升级与失败回滚

