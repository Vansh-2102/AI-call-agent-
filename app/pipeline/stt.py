"""Speech-to-Text (STT) wrapper: Sarvam AI (Saaras) primary + Deepgram Nova-2 fallback."""

import asyncio
import audioop
import io
import time
import wave
from dataclasses import dataclass
from typing import Optional

import httpx

from app.config import settings


SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"
DEEPGRAM_STT_URL = "https://api.deepgram.com/v1/listen"


@dataclass
class STTResult:
    transcript: str
    language_detected: str
    provider: str
    latency_ms: float


def pcm16_8khz_to_wav16khz(pcm_8khz: bytes) -> bytes:
    """Upsample 8kHz 16-bit mono PCM to 16kHz WAV bytes for higher STT accuracy."""
    pcm_16khz, _ = audioop.ratecv(pcm_8khz, 2, 1, 8000, 16000, None)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(pcm_16khz)
    return buf.getvalue()


def _normalize_lang_code(code: Optional[str]) -> str:
    if not code:
        return "en"
    lower = code.lower()
    if lower.startswith("hi"):
        return "hi"
    return "en"


class STTService:
    """Async STT orchestrator with strict per-stage timeouts and automatic failover."""

    def __init__(self, timeout_sec: Optional[float] = None) -> None:
        self.timeout_sec = timeout_sec if timeout_sec is not None else settings.STT_TIMEOUT_SEC

    async def _transcribe_sarvam(self, wav_bytes: bytes) -> tuple[str, str]:
        if not settings.SARVAM_API_KEY:
            raise RuntimeError("SARVAM_API_KEY not configured")

        headers = {"api-subscription-key": settings.SARVAM_API_KEY}
        files = {"file": ("audio.wav", wav_bytes, "audio/wav")}
        data = {
            "model": "saaras:v2",
            "language_code": "unknown",
        }
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(SARVAM_STT_URL, headers=headers, files=files, data=data)
            resp.raise_for_status()
            payload = resp.json()

        transcript = (payload.get("transcript") or "").strip()
        lang = _normalize_lang_code(payload.get("language_code"))
        return transcript, lang

    async def _transcribe_deepgram(self, wav_bytes: bytes) -> tuple[str, str]:
        if not settings.DEEPGRAM_API_KEY:
            raise RuntimeError("DEEPGRAM_API_KEY not configured")

        headers = {
            "Authorization": f"Token {settings.DEEPGRAM_API_KEY}",
            "Content-Type": "audio/wav",
        }
        params = {
            "model": "nova-2",
            "detect_language": "true",
            "smart_format": "true",
        }
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(DEEPGRAM_STT_URL, headers=headers, params=params, content=wav_bytes)
            resp.raise_for_status()
            payload = resp.json()

        alt = (
            payload.get("results", {})
            .get("channels", [{}])[0]
            .get("alternatives", [{}])[0]
        )
        transcript = (alt.get("transcript") or "").strip()
        detected = (
            payload.get("results", {})
            .get("channels", [{}])[0]
            .get("detected_language")
        )
        return transcript, _normalize_lang_code(detected)

    async def transcribe(self, pcm_8khz: bytes) -> STTResult:
        """
        Transcribe 8kHz 16-bit PCM audio using Sarvam Saaras -> Deepgram Nova-2 fallback.
        Never raises on provider failure; returns empty transcript with provider='none'.
        """
        t0 = time.perf_counter()
        if not pcm_8khz:
            return STTResult(transcript="", language_detected="en", provider="none", latency_ms=0.0)

        wav_bytes = pcm16_8khz_to_wav16khz(pcm_8khz)

        # Primary: Sarvam AI (Saaras)
        try:
            transcript, lang = await asyncio.wait_for(
                self._transcribe_sarvam(wav_bytes),
                timeout=self.timeout_sec,
            )
            if transcript:
                return STTResult(
                    transcript=transcript,
                    language_detected=lang,
                    provider="sarvam",
                    latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
        except Exception:
            pass

        # Fallback: Deepgram Nova-2
        try:
            transcript, lang = await asyncio.wait_for(
                self._transcribe_deepgram(wav_bytes),
                timeout=self.timeout_sec,
            )
            if transcript:
                return STTResult(
                    transcript=transcript,
                    language_detected=lang,
                    provider="deepgram",
                    latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
        except Exception:
            pass

        return STTResult(
            transcript="",
            language_detected="en",
            provider="none",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )
