"""Concurrent inbound Twilio WebSocket load simulator (p50/p95/p99 latency & throughput)."""

import argparse
import asyncio
import base64
import json
import math
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import websockets


DEFAULT_MULAW_PATH = Path(__file__).resolve().parents[1] / "assets" / "cached_audio" / "filler_en.mulaw"
MULAW_SILENCE_FRAME = b"\xff" * 160  # 20ms of 8kHz μ-law silence


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo)


def _to_ws_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.startswith("https://"):
        return "wss://" + base[len("https://") :] + "/media-stream"
    if base.startswith("http://"):
        return "ws://" + base[len("http://") :] + "/media-stream"
    return f"ws://{base}/media-stream"


async def simulate_single_caller(
    base_url: str,
    ws_url: str,
    mulaw_audio: bytes,
    timeout_sec: float = 12.0,
) -> tuple[bool, float, str]:
    """
    Simulate one complete Twilio inbound call:
    POST /voice/inbound -> WSS /media-stream -> start -> stream .mulaw -> wait response -> stop.
    Returns (success, turn_latency_ms, error_msg).
    """
    call_sid = f"LOAD-{uuid.uuid4().hex[:12]}"
    stream_sid = f"MZ-{uuid.uuid4().hex[:12]}"

    try:
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(
                f"{base_url.rstrip('/')}/voice/inbound",
                data={"CallSid": call_sid, "From": "+919876543201"},
            )
            if resp.status_code != 200:
                return False, 0.0, f"HTTP {resp.status_code}"

        async with websockets.connect(ws_url, open_timeout=timeout_sec) as ws:
            await ws.send(
                json.dumps(
                    {
                        "event": "start",
                        "start": {
                            "streamSid": stream_sid,
                            "callSid": call_sid,
                            "customParameters": {"direction": "inbound"},
                        },
                    }
                )
            )

            # Drain initial greeting frame
            await asyncio.wait_for(ws.recv(), timeout=timeout_sec)

            # Stream pre-recorded 8kHz .mulaw speech + 600ms silence to trigger VAD SPEECH_END
            speech_chunks = [mulaw_audio[i : i + 160] for i in range(0, min(len(mulaw_audio), 160 * 30), 160)]
            for chunk in speech_chunks:
                await ws.send(
                    json.dumps(
                        {
                            "event": "media",
                            "streamSid": stream_sid,
                            "media": {"payload": base64.b64encode(chunk).decode("ascii")},
                        }
                    )
                )
                await asyncio.sleep(0.01)

            for _ in range(30):
                await ws.send(
                    json.dumps(
                        {
                            "event": "media",
                            "streamSid": stream_sid,
                            "media": {"payload": base64.b64encode(MULAW_SILENCE_FRAME).decode("ascii")},
                        }
                    )
                )
                await asyncio.sleep(0.01)

            t_speech_end = time.perf_counter()

            # Wait for first AI response media frame
            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=timeout_sec)
                msg: dict[str, Any] = json.loads(raw)
                if msg.get("event") == "media":
                    latency_ms = round((time.perf_counter() - t_speech_end) * 1000, 2)
                    break

            await ws.send(json.dumps({"event": "stop", "streamSid": stream_sid}))
            return True, latency_ms, ""

    except Exception as exc:
        return False, 0.0, str(exc)


async def run_load_tier(
    base_url: str,
    concurrency: int,
    mulaw_audio: bytes,
) -> dict[str, Any]:
    """Run N concurrent inbound callers and return aggregated latency & error metrics."""
    ws_url = _to_ws_url(base_url)
    t0 = time.perf_counter()
    results = await asyncio.gather(
        *[simulate_single_caller(base_url, ws_url, mulaw_audio) for _ in range(concurrency)]
    )
    elapsed_sec = max(0.001, time.perf_counter() - t0)

    latencies = sorted(lat for ok, lat, _ in results if ok)
    errors = [err for ok, _, err in results if not ok]
    success_count = len(latencies)
    error_count = len(errors)
    error_rate = round((error_count / concurrency) * 100, 2)
    throughput = round(concurrency / elapsed_sec, 2)

    return {
        "concurrency": concurrency,
        "success": success_count,
        "errors": error_count,
        "error_rate_pct": error_rate,
        "throughput_cps": throughput,
        "p50_ms": round(_percentile(latencies, 50), 2),
        "p95_ms": round(_percentile(latencies, 95), 2),
        "p99_ms": round(_percentile(latencies, 99), 2),
        "elapsed_sec": round(elapsed_sec, 2),
        "sample_error": errors[0] if errors else "",
    }


async def main_async(base_url: str, concurrency_tiers: list[int], audio_path: Path) -> None:
    mulaw_audio = audio_path.read_bytes() if audio_path.exists() else (b"\x7f" * 4800)
    print(f"Load Test Target: {base_url} | Audio Clip: {audio_path.name} ({len(mulaw_audio)} bytes)")
    print("-" * 92)
    print(
        f"{'Concurrency':>11} | {'Success':>7} | {'Errors':>6} | {'Err%':>6} | "
        f"{'Throughput':>10} | {'p50(ms)':>8} | {'p95(ms)':>8} | {'p99(ms)':>8}"
    )
    print("-" * 92)

    for n in concurrency_tiers:
        stats = await run_load_tier(base_url, n, mulaw_audio)
        print(
            f"{stats['concurrency']:>11} | {stats['success']:>7} | {stats['errors']:>6} | "
            f"{stats['error_rate_pct']:>5.1f}% | {stats['throughput_cps']:>7.2f}/s | "
            f"{stats['p50_ms']:>8.1f} | {stats['p95_ms']:>8.1f} | {stats['p99_ms']:>8.1f}"
        )
        if stats["sample_error"]:
            print(f"  Sample error at N={n}: {stats['sample_error']}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Inbound WebSocket Load Test Simulator")
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="Base HTTP URL of running FastAPI server (default: http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--concurrency",
        nargs="+",
        type=int,
        default=[10, 25, 50],
        help="Concurrency tiers to test (e.g. --concurrency 10 25 50)",
    )
    parser.add_argument(
        "--audio-file",
        type=Path,
        default=DEFAULT_MULAW_PATH,
        help="Path to 8kHz .mulaw audio clip",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    asyncio.run(main_async(args.base_url, args.concurrency, args.audio_file))
