"""Text-to-Speech (TTS) wrapper: Sarvam AI (Bulbul) -> Edge-TTS -> Cached .mulaw fallback."""

import asyncio
import audioop
import base64
import io
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, cast

import edge_tts
import httpx

from app.config import settings


SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
CACHED_AUDIO_DIR = Path(__file__).resolve().parents[2] / "assets" / "cached_audio"

EDGE_VOICES = {
    "hi": "hi-IN-SwaraNeural",
    "en": "en-IN-NeerjaNeural",
}


@dataclass
class TTSResult:
    mulaw_audio: bytes
    language: str
    provider: str
    latency_ms: float


def wav_bytes_to_mulaw8k(wav_bytes: bytes) -> bytes:
    """Decode WAV bytes and convert to 8kHz mono μ-law."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        rate = wf.getframerate()
        pcm = wf.readframes(wf.getnframes())

    if channels == 2:
        pcm = audioop.tomono(pcm, sampwidth, 0.5, 0.5)
    if sampwidth != 2:
        pcm = audioop.lin2lin(pcm, sampwidth, 2)
    if rate != 8000:
        pcm, _ = audioop.ratecv(pcm, 2, 1, rate, 8000, None)
    return audioop.lin2ulaw(pcm, 2)


def mp3_bytes_to_mulaw8k(mp3_bytes: bytes) -> bytes:
    """Decode MP3 bytes to 8kHz mono μ-law using PyAV (or pydub fallback)."""
    try:
        import av  # type: ignore

        container = av.open(io.BytesIO(mp3_bytes), format="mp3", mode="r")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=8000)
        pcm_chunks: list[bytes] = []
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                pcm_chunks.append(bytes(resampled.planes[0]))
        for resampled in resampler.resample(None):
            pcm_chunks.append(bytes(resampled.planes[0]))
        pcm_8k = b"".join(pcm_chunks)
        return audioop.lin2ulaw(pcm_8k, 2)
    except Exception:
        from pydub import AudioSegment

        seg = cast(Any, AudioSegment.from_file(io.BytesIO(mp3_bytes), format="mp3"))
        seg = seg.set_frame_rate(8000).set_channels(1).set_sample_width(2)
        return audioop.lin2ulaw(seg.raw_data, 2)


def load_cached_audio(clip_name: str) -> bytes:
    """Load a pre-generated 8kHz .mulaw file from assets/cached_audio/."""
    path = CACHED_AUDIO_DIR / f"{clip_name}.mulaw"
    if path.exists():
        return path.read_bytes()
    return b""


def chunk_mulaw_frames(mulaw_bytes: bytes, chunk_size: int = 160) -> list[bytes]:
    """Split 8kHz μ-law audio into 20ms Twilio frames (160 bytes per frame)."""
    return [mulaw_bytes[i : i + chunk_size] for i in range(0, len(mulaw_bytes), chunk_size)]


class TTSService:
    """Async TTS orchestrator: Sarvam Bulbul -> Edge-TTS -> Cached .mulaw fallback."""

    def __init__(self, timeout_sec: Optional[float] = None) -> None:
        self.timeout_sec = timeout_sec if timeout_sec is not None else settings.TTS_TIMEOUT_SEC

    async def _synthesize_sarvam(self, text: str, lang: str) -> bytes:
        if not settings.SARVAM_API_KEY:
            raise RuntimeError("SARVAM_API_KEY not configured")

        target_lang = "hi-IN" if lang == "hi" else "en-IN"
        speaker = "anushka" if lang == "hi" else "meera"
        headers = {
            "api-subscription-key": settings.SARVAM_API_KEY,
            "Content-Type": "application/json",
        }
        payload = {
            "inputs": [text[:500]],
            "target_language_code": target_lang,
            "speaker": speaker,
            "model": "bulbul:v2",
            "speech_sample_rate": 8000,
            "enable_preprocessing": True,
        }
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(SARVAM_TTS_URL, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

        audios = data.get("audios") or []
        if not audios:
            raise RuntimeError("Sarvam TTS returned empty audios list")
        wav_bytes = base64.b64decode(audios[0])
        return wav_bytes_to_mulaw8k(wav_bytes)

    async def _synthesize_edge(self, text: str, lang: str) -> bytes:
        voice = EDGE_VOICES.get(lang, EDGE_VOICES["en"])
        communicate = edge_tts.Communicate(text, voice)
        mp3_buf = bytearray()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                mp3_buf.extend(chunk["data"])
        if not mp3_buf:
            raise RuntimeError("Edge-TTS produced no audio")
        return await asyncio.to_thread(mp3_bytes_to_mulaw8k, bytes(mp3_buf))

    async def synthesize(self, text: str, lang: str = "en") -> TTSResult:
        """
        Synthesize speech to 8kHz μ-law audio using Sarvam Bulbul -> Edge-TTS -> Cached fallback.
        """
        t0 = time.perf_counter()
        if not text.strip():
            return TTSResult(mulaw_audio=b"", language=lang, provider="none", latency_ms=0.0)

        # Primary: Sarvam AI (Bulbul)
        try:
            mulaw = await asyncio.wait_for(
                self._synthesize_sarvam(text, lang),
                timeout=self.timeout_sec,
            )
            if mulaw:
                return TTSResult(
                    mulaw_audio=mulaw,
                    language=lang,
                    provider="sarvam",
                    latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
        except Exception:
            pass

        # Fallback 1: Edge-TTS
        try:
            mulaw = await asyncio.wait_for(
                self._synthesize_edge(text, lang),
                timeout=max(self.timeout_sec, 4.0),
            )
            if mulaw:
                return TTSResult(
                    mulaw_audio=mulaw,
                    language=lang,
                    provider="edge_tts",
                    latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
        except Exception:
            pass

        # Fallback 2: Pre-cached apology clip
        clip_name = "apology_hi" if lang == "hi" else "apology_en"
        cached = load_cached_audio(clip_name)
        return TTSResult(
            mulaw_audio=cached,
            language=lang,
            provider="cached_fallback",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )
