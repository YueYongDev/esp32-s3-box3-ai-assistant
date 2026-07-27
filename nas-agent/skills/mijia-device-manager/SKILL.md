---
name: mijia-device-manager
description: 通过米家 MCP 工具发现、查询和控制小米/米家智能家居设备与场景。用户提到米家、小米智能设备、家中灯具/插座/空调/传感器/小爱音箱，或要求列出设备、查询状态、开关设备、调节亮度/颜色/色温、执行动作/场景、查询耗材和统计数据时使用。
---

# 米家设备管理

通过 `mcp__mijia_*` 工具操作米家云端设备。Skill 只规定工作流；不得把“准备调用”说成“已经完成”。

## 操作流程

1. 首次处理一个家庭或设备时，先调用 `mcp__mijia_list_devices`。从结果中确认设备名、`did`、`model`、在线状态、家庭和房间。
2. 名称不唯一或用户描述含糊时，列出匹配项并询问；名称唯一时优先把 `did` 传给后续工具。
3. 查询或修改未知属性前，调用 `mcp__mijia_get_device_spec`，使用设备实际支持的属性名、类型、范围和枚举值。
4. 查询状态时调用 `mcp__mijia_get_device_properties`。只查询用户关心的属性，避免读取整台设备的所有属性。
5. 设置属性时调用 `mcp__mijia_set_device_property`；执行设备动作时调用 `mcp__mijia_run_device_action`。
6. 工具成功后简短确认实际结果。失败时说明工具返回的原因，不要猜测设备已执行。

## 常用映射

| 用户意图 | 工具 / 属性 |
|---|---|
| 查看家庭、房间 | `mcp__mijia_list_homes` |
| 查看设备 | `mcp__mijia_list_devices` |
| 查询开关、亮度等 | `mcp__mijia_get_device_properties` |
| 开关设备 | `set_device_property`，属性通常为 `on`，值为 `"true"` / `"false"` |
| 调节亮度 | `set_device_property`，属性通常为 `brightness` |
| 调节色温 | 先查规格；属性通常为 `color-temperature` |
| 执行动作 | `mcp__mijia_run_device_action` |
| 查看 / 运行场景 | `list_scenes` / `run_scene` |
| 查看滤芯、电池等耗材 | `mcp__mijia_list_consumables` |
| 查询耗电量等统计 | `mcp__mijia_get_statistics`；不得假设所有型号使用同一个统计键 |
| 让小爱音箱执行一句话 | `mcp__mijia_run_speaker_command` |

属性名只作为常见提示，设备规格结果优先。

## 安全规则

- 查询、开关普通灯具、调节亮度等低风险且明确的请求可直接执行。
- 解锁门锁、开启门窗、关闭安防、开启炉具/取暖器等可能影响人身或财产安全的操作，调用工具前必须复述目标并取得用户明确确认。
- 批量控制或运行场景前，若场景名称不能清楚表达影响范围，先用 `list_scenes` 确认并询问用户。
- 不展示或转述米家认证文件、Token、Cookie 等凭证内容。
- 不调用 `mcp__mijia_login` 或 `mcp__mijia_login_status`。本 Agent 的 MCP 连接按工具调用建立，扫码登录必须由管理员在管理后台完成。

## 认证未就绪

若米家工具提示认证文件不存在或认证失效，停止设备操作并告诉用户：“请管理员打开 NAS Agent 管理后台，在‘米家智能家居’卡片中完成扫码登录。”不要编造二维码或尝试用其他工具读取凭证。
