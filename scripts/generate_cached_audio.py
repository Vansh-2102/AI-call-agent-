"""Pre-generate 8kHz mono .mulaw audio clips in assets/cached_audio/ using Edge-TTS."""

import asyncio
import audioop
import math
import struct
from pathlib import Path

from app.pipeline.tts import CACHED_AUDIO_DIR, TTSService


CLIPS: dict[str, tuple[str, str]] = {
    "greeting_bilingual": (
        "en",
        "Namaste! Welcome to the Hostel Fee and Administration Helpline. "
        "Please tell me how I can help you today, in English or Hindi.",
    ),
    "filler_hi": (
        "hi",
        "एक सेकंड, मैं चेक कर रहा हूँ।",
    ),
    "filler_en": (
        "en",
        "One moment while I check that for you.",
    ),
    "silence_prompt": (
        "hi",
        "क्या आप लाइन पर हैं? Are you still there?",
    ),
    "apology_hi": (
        "hi",
        "माफ कीजिए, अभी तकनीकी समस्या आ रही है। मैंने आपके लिए कॉलबैक अनुरोध दर्ज कर दिया है।",
    ),
    "apology_en": (
        "en",
        "I am sorry, I am experiencing a technical issue right now. I have logged a callback request for you.",
    ),
    "goodbye_bilingual": (
        "hi",
        "धन्यवाद, आपका दिन शुभ हो। Thank you for calling.",
    ),
}


def _fallback_tone_mulaw(duration_sec: float = 0.6, freq_hz: float = 440.0) -> bytes:
    """Generate a soft 8kHz μ-law chime if offline."""
    sample_rate = 8000
    num_samples = int(sample_rate * duration_sec)
    pcm = bytearray()
    for i in range(num_samples):
        envelope = min(1.0, i / 400.0) * min(1.0, (num_samples - i) / 400.0)
        sample = int(4000 * envelope * math.sin(2 * math.pi * freq_hz * i / sample_rate))
        pcm.extend(struct.pack("<h", sample))
    return audioop.lin2ulaw(bytes(pcm), 2)


async def generate_all_clips() -> dict[str, int]:
    """Generate all pre-cached .mulaw clips and return {clip_name: byte_length}."""
    CACHED_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    tts = TTSService(timeout_sec=8.0)
    results: dict[str, int] = {}

    for name, (lang, text) in CLIPS.items():
        out_path = CACHED_AUDIO_DIR / f"{name}.mulaw"
        try:
            mulaw = await tts._synthesize_edge(text, lang)
            source = "edge-tts"
        except Exception as exc:
            mulaw = _fallback_tone_mulaw()
            source = f"fallback-tone ({exc})"

        out_path.write_bytes(mulaw)
        results[name] = len(mulaw)
        print(f"Generated {out_path.name}: {len(mulaw)} bytes ({source})")

    return results


if __name__ == "__main__":
    asyncio.run(generate_all_clips())
