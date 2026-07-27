#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
from pathlib import Path

import websockets


async def run(
    url: str,
    token: str,
    output: Path,
    input_pcm: Path | None = None,
    turns: int = 1,
) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    pcm = (
        input_pcm.read_bytes()
        if input_pcm
        else bytes(16000 * 2 // 2)  # 500 ms, PCM16 mono 16 kHz silence
    )
    async with websockets.connect(url, additional_headers=headers) as ws:
        await ws.send(
            json.dumps(
                {
                    "type": "session.update",
                    "session": {
                        "instructions": "这是部署连通性测试。",
                        "input_audio_format": "pcm",
                        "output_audio_format": "pcm",
                    },
                },
                ensure_ascii=False,
            )
        )
        print("<", await ws.recv())
        for turn in range(1, turns + 1):
            turn_started = time.monotonic()
            audio = bytearray()
            first_audio_reported = False
            for offset in range(0, len(pcm), 12800):
                await ws.send(
                    json.dumps(
                        {
                            "type": "input_audio_buffer.append",
                            "audio": base64.b64encode(
                                pcm[offset : offset + 12800]
                            ).decode("ascii"),
                        }
                    )
                )
            await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            committed = json.loads(await ws.recv())
            print(f"turn {turn} <", committed)
            if committed.get("type") != "input_audio_buffer.committed":
                raise RuntimeError("server did not acknowledge audio commit")
            await ws.send(json.dumps({"type": "response.create"}))
            answer = ""
            while True:
                event = json.loads(await ws.recv())
                event_type = event.get("type")
                if event_type == "response.audio.delta":
                    audio.extend(base64.b64decode(event["delta"]))
                    if not first_audio_reported:
                        print(
                            f"turn {turn} < first response.audio.delta "
                            f"at {time.monotonic() - turn_started:.3f}s"
                        )
                        first_audio_reported = True
                else:
                    print(
                        f"turn {turn} < at "
                        f"{time.monotonic() - turn_started:.3f}s",
                        event,
                    )
                if event_type == "response.audio_transcript.done":
                    answer = str(event.get("transcript") or "")
                if event_type in {"response.done", "error"}:
                    if event_type == "error":
                        raise RuntimeError(str(event.get("error")))
                    break
            turn_output = output.with_name(
                f"{output.stem}-turn-{turn}{output.suffix}"
            )
            turn_output.write_bytes(audio)
            print(
                f"turn {turn}: answer={answer!r}, audio={len(audio)} bytes, "
                f"output={turn_output}"
            )
            if not answer or not audio:
                raise RuntimeError(f"turn {turn} returned incomplete response")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="ws://127.0.0.1:8765/api-ws/v1/realtime")
    parser.add_argument("--token", required=True)
    parser.add_argument("--output", type=Path, default=Path("smoke-output.pcm"))
    parser.add_argument("--input-pcm", type=Path)
    parser.add_argument("--turns", type=int, default=1)
    args = parser.parse_args()
    asyncio.run(
        run(
            args.url,
            args.token,
            args.output,
            input_pcm=args.input_pcm,
            turns=args.turns,
        )
    )


if __name__ == "__main__":
    main()
