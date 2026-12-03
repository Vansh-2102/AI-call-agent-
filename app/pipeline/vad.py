"""Lightweight energy-based Voice Activity Detection (VAD) for 8kHz 16-bit PCM & μ-law."""

import audioop
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

import numpy as np


SAMPLE_RATE_HZ = 8000
SAMPLE_WIDTH_BYTES = 2  # 16-bit PCM
FRAME_DURATION_MS = 20  # Twilio sends 20ms chunks (160 samples = 320 bytes PCM16)


class VADEvent(str, Enum):
    SILENCE = "silence"
    SPEECH_START = "speech_start"
    SPEECH_CONTINUE = "speech_continue"
    SPEECH_END = "speech_end"


def mulaw_to_pcm16(mulaw_bytes: bytes) -> bytes:
    """Convert 8kHz mono μ-law bytes to 8kHz 16-bit signed linear PCM."""
    if not mulaw_bytes:
        return b""
    return audioop.ulaw2lin(mulaw_bytes, SAMPLE_WIDTH_BYTES)


def pcm16_to_mulaw(pcm_bytes: bytes) -> bytes:
    """Convert 8kHz 16-bit signed linear PCM to 8kHz mono μ-law bytes."""
    if not pcm_bytes:
        return b""
    return audioop.lin2ulaw(pcm_bytes, SAMPLE_WIDTH_BYTES)


def compute_rms_energy(pcm_frame: bytes) -> float:
    """Compute RMS energy of an 8kHz 16-bit little-endian PCM frame."""
    if len(pcm_frame) < SAMPLE_WIDTH_BYTES:
        return 0.0
    samples = np.frombuffer(pcm_frame, dtype=np.int16).astype(np.float32)
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples * samples)))


@dataclass
class VoiceActivityDetector:
    """
    Stateful energy-based VAD for 8kHz 16-bit PCM frames.
    Tracks speech onset (for barge-in) and trailing silence (for end-of-speech).
    """

    energy_threshold: float = 450.0
    barge_in_frames: int = 3          # ~60ms consecutive speech to trigger barge-in
    min_speech_frames: int = 5        # ~100ms minimum utterance to avoid transient clicks
    end_silence_frames: int = 25      # ~500ms trailing silence -> speech_end
    adaptive_noise_floor: bool = True

    _in_speech: bool = False
    _speech_frame_count: int = 0
    _silence_frame_count: int = 0
    _noise_floor: float = 150.0
    _buffer: bytearray = field(default_factory=bytearray)

    def reset(self) -> None:
        """Reset utterance state while preserving noise floor estimate."""
        self._in_speech = False
        self._speech_frame_count = 0
        self._silence_frame_count = 0
        self._buffer.clear()

    def is_speech(self, pcm_frame: bytes) -> bool:
        """Return True if the 16-bit PCM frame exceeds the active energy threshold."""
        rms = compute_rms_energy(pcm_frame)
        threshold = max(self.energy_threshold, self._noise_floor * 2.5) if self.adaptive_noise_floor else self.energy_threshold
        if rms <= threshold and not self._in_speech and self.adaptive_noise_floor:
            # Exponential moving average of background noise
            self._noise_floor = 0.95 * self._noise_floor + 0.05 * rms
        return rms > threshold

    def process_mulaw(self, mulaw_frame: bytes) -> tuple[VADEvent, Optional[bytes]]:
        """Convenience wrapper accepting 8kHz μ-law bytes directly."""
        pcm_frame = mulaw_to_pcm16(mulaw_frame)
        return self.process_pcm(pcm_frame)

    def process_pcm(self, pcm_frame: bytes) -> tuple[VADEvent, Optional[bytes]]:
        """
        Process one 8kHz 16-bit PCM frame.
        Returns (VADEvent, completed_utterance_pcm_or_None).
        """
        speech_detected = self.is_speech(pcm_frame)

        if speech_detected:
            self._silence_frame_count = 0
            self._speech_frame_count += 1
            self._buffer.extend(pcm_frame)

            if not self._in_speech:
                if self._speech_frame_count >= self.barge_in_frames:
                    self._in_speech = True
                    return VADEvent.SPEECH_START, None
                return VADEvent.SILENCE, None
            return VADEvent.SPEECH_CONTINUE, None

        # Silence frame
        if self._in_speech:
            self._silence_frame_count += 1
            self._buffer.extend(pcm_frame)

            if self._silence_frame_count >= self.end_silence_frames:
                utterance = bytes(self._buffer)
                valid = self._speech_frame_count >= self.min_speech_frames
                self.reset()
                if valid:
                    return VADEvent.SPEECH_END, utterance
                return VADEvent.SILENCE, None
            return VADEvent.SPEECH_CONTINUE, None

        # Not in speech: decay pre-speech counter if transient spike ended
        if self._speech_frame_count > 0:
            self._speech_frame_count = 0
            self._buffer.clear()
        return VADEvent.SILENCE, None
