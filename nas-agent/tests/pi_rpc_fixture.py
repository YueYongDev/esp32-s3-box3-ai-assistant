from __future__ import annotations

import json
import sys
import time


def emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    event = json.loads(line)
    if event["type"] == "abort":
        emit({"type": "response", "command": "abort", "success": True})
        continue
    if event["type"] != "prompt":
        continue
    emit(
        {
            "id": event["id"],
            "type": "response",
            "command": "prompt",
            "success": True,
        }
    )
    if event["message"] == "slow":
        time.sleep(5)
    emit({"type": "agent_start"})
    emit(
        {
            "type": "tool_execution_start",
            "toolName": "mcp__mijia_list_devices",
        }
    )
    emit(
        {
            "type": "tool_execution_end",
            "toolName": "mcp__mijia_list_devices",
            "isError": False,
        }
    )
    for delta in ("客厅", "有一盏灯。"):
        emit(
            {
                "type": "message_update",
                "assistantMessageEvent": {
                    "type": "text_delta",
                    "delta": delta,
                },
            }
        )
    emit({"type": "agent_end"})
    emit({"type": "agent_settled"})
