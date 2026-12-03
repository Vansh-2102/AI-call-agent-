"""Real-time local microphone <-> speaker client for /media-stream (bypasses Twilio PSTN)."""

import argparse
import asyncio
import audioop
import base64
import json
import queue
import uuid

import httpx
import numpy as np
import sounddevice as sd
import websockets


SAMPLE_RATE = 8000
BLOCK_SIZE = 160  # 20ms at 8kHz


async def run_realtime_call(base_url: str, direction: str, student_id: str) -> None:
    call_sid = f"LOCAL-{uuid.uuid4().hex[:10]}"
    stream_sid = f"MZ-{uuid.uuid4().hex[:10]}"

    # Create call record via /voice/inbound (if inbound)
    if direction == "inbound":
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{base_url.rstrip('/')}/voice/inbound",
                data={"CallSid": call_sid, "From": "+919720022179"},
            )
            resp.raise_for_status()

    ws_base = base_url.rstrip("/").replace("https://", "wss://").replace("http://", "ws://")
    ws_url = f"{ws_base}/media-stream"

    mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)
    speaker_buf: queue.Queue[bytes] = queue.Queue(maxsize=500)
    loop = asyncio.get_running_loop()

    def mic_callback(indata: np.ndarray, _frames: int, _time_info: object, _status: object) -> None:
        pcm_bytes = indata.astype(np.int16).tobytes()
        mulaw = audioop.lin2ulaw(pcm_bytes, 2)
        try:
            loop.call_soon_threadsafe(mic_queue.put_nowait, mulaw)
        except asyncio.QueueFull:
            pass

    def speaker_callback(outdata: np.ndarray, frames: int, _time_info: object, _status: object) -> None:
        needed = frames * 2
        buf = bytearray()
        while len(buf) < needed:
            try:
                chunk = speaker_buf.get_nowait()
                buf.extend(chunk)
            except queue.Empty:
                break
        if len(buf) < needed:
            buf.extend(b"\x00" * (needed - len(buf)))
        arr = np.frombuffer(bytes(buf[:needed]), dtype=np.int16).reshape(-1, 1)
        outdata[:] = arr

    print(f"\nConnecting to {ws_url} (CallSid={call_sid}, mode={direction})...")
    async with websockets.connect(ws_url) as ws:
        custom_params: dict[str, str] = {"direction": direction}
        if direction == "outbound" and student_id:
            custom_params["student_id"] = student_id
            custom_params["verified"] = "true"

        await ws.send(
            json.dumps(
                {
                    "event": "start",
                    "start": {
                        "streamSid": stream_sid,
                        "callSid": call_sid,
                        "customParameters": custom_params,
                    },
                }
            )
        )

        print("Connected! Speak into your microphone in English or Hindi (Ctrl+C to hang up).\n")

        with (
            sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=BLOCK_SIZE,
                callback=mic_callback,
            ),
            sd.OutputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=BLOCK_SIZE,
                callback=speaker_callback,
            ),
        ):
            async def _send_mic() -> None:
                while True:
                    mulaw = await mic_queue.get()
                    await ws.send(
                        json.dumps(
                            {
                                "event": "media",
                                "streamSid": stream_sid,
                                "media": {"payload": base64.b64encode(mulaw).decode("ascii")},
                            }
                        )
                    )

            async def _recv_speaker() -> None:
                async for raw in ws:
                    msg = json.loads(raw)
                    ev = msg.get("event")
                    if ev == "media":
                        mulaw = base64.b64decode(msg["media"]["payload"])
                        pcm = audioop.ulaw2lin(mulaw, 2)
                        try:
                            speaker_buf.put_nowait(pcm)
                        except queue.Full:
                            pass
                    elif ev == "clear":
                        while not speaker_buf.empty():
                            try:
                                speaker_buf.get_nowait()
                            except queue.Empty:
                                break

            sender = asyncio.create_task(_send_mic())
            receiver = asyncio.create_task(_recv_speaker())
            try:
                await asyncio.gather(sender, receiver)
            except (asyncio.CancelledError, KeyboardInterrupt):
                pass
            finally:
                sender.cancel()
                receiver.cancel()
                try:
                    await ws.send(json.dumps({"event": "stop", "streamSid": stream_sid}))
                except Exception:
                    pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Real-time local microphone voice test")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--mode", choices=["inbound", "outbound"], default="inbound")
    parser.add_argument("--student-id", default="STU-1001")
    args = parser.parse_args()
    try:
        asyncio.run(run_realtime_call(args.base_url, args.mode, args.student_id))
    except KeyboardInterrupt:
        print("\nCall ended.")
