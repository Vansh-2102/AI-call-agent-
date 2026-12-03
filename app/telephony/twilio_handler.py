"""Twilio webhook signature verification, PII log masking, and bidirectional /media-stream handler."""

import asyncio
import base64
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from twilio.request_validator import RequestValidator

from app.config import settings
from app.db.database import (
    create_callback,
    get_student_by_id,
    insert_call_turn,
    update_call_status,
    verify_student_dob,
)
from app.db.models import mask_phone, mask_student_id
from app.pipeline.llm import CallSessionState, LLMService
from app.pipeline.stt import STTService
from app.pipeline.tts import TTSService, chunk_mulaw_frames, load_cached_audio
from app.pipeline.vad import VADEvent, VoiceActivityDetector

logger = logging.getLogger("voice_agent.telephony")

# Regexes for PII log redaction & verbal verification extraction
_DOB_RE = re.compile(r"\b(\d{4}[-/]\d{2}[-/]\d{2}|\d{2}[-/]\d{2}[-/]\d{4})\b")
_STUDENT_ID_RE = re.compile(r"\bSTU[-\s]?(\d{3,6})\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"(\+?\d[\d\-\s]{7,13}\d)")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact_pii_for_log(text: str) -> str:
    """Mask DOBs, full student IDs, and phone numbers before writing to plain-text logs."""
    redacted = _DOB_RE.sub("[DOB-REDACTED]", text)
    redacted = _STUDENT_ID_RE.sub(lambda m: mask_student_id(f"STU-{m.group(1)}"), redacted)
    redacted = _PHONE_RE.sub(lambda m: mask_phone(m.group(1)), redacted)
    return redacted


def _normalize_dob(raw_dob: str) -> Optional[str]:
    """Normalize YYYY-MM-DD, DD-MM-YYYY, or DD/MM/YYYY into YYYY-MM-DD."""
    cleaned = raw_dob.strip().replace("/", "-")
    parts = cleaned.split("-")
    if len(parts) != 3:
        return None
    if len(parts[0]) == 4:
        return f"{parts[0]}-{parts[1].zfill(2)}-{parts[2].zfill(2)}"
    if len(parts[2]) == 4:
        return f"{parts[2]}-{parts[1].zfill(2)}-{parts[0].zfill(2)}"
    return None


async def verify_twilio_signature(request: Request) -> None:
    """
    FastAPI dependency to validate X-Twilio-Signature HMAC-SHA1 on Twilio webhooks.
    Bypassed when SKIP_TWILIO_SIGNATURE=true (for local development / load testing).
    """
    if settings.SKIP_TWILIO_SIGNATURE:
        return

    signature = request.headers.get("X-Twilio-Signature", "")
    if not signature or not settings.TWILIO_AUTH_TOKEN:
        raise HTTPException(status_code=403, detail="Missing Twilio signature or auth token")

    validator = RequestValidator(settings.TWILIO_AUTH_TOKEN)
    form_data = await request.form()
    params = {k: str(v) for k, v in form_data.items()}

    # Reconstruct public URL (respecting ngrok/reverse-proxy PUBLIC_BASE_URL)
    base = settings.PUBLIC_BASE_URL.rstrip("/")
    url = f"{base}{request.url.path}"
    if request.url.query:
        url = f"{url}?{request.url.query}"

    if not validator.validate(url, params, signature):
        # Also try raw request.url in case called directly without proxy
        if not validator.validate(str(request.url), params, signature):
            raise HTTPException(status_code=403, detail="Invalid X-Twilio-Signature")


class TwilioMediaSession:
    """Manages one bidirectional Twilio <Connect><Stream> WebSocket call session."""

    def __init__(self, websocket: WebSocket) -> None:
        self.ws = websocket
        self.stream_sid: str = ""
        self.call_sid: str = ""
        self.session: Optional[CallSessionState] = None
        self.vad = VoiceActivityDetector()
        self.stt = STTService()
        self.llm = LLMService()
        self.tts = TTSService()

        self._turn_index: int = 0
        self._tts_task: Optional[asyncio.Task[None]] = None
        self._processing_task: Optional[asyncio.Task[None]] = None
        self._silence_task: Optional[asyncio.Task[None]] = None
        self._is_speaking: bool = False
        self._last_activity_ts: float = time.monotonic()
        self._silence_timeouts: int = 0
        self._closed: bool = False
        self._outcome: str = "faq_resolved"

    async def _send_media_frames(self, mulaw_bytes: bytes) -> None:
        """Stream 8kHz μ-law audio in 20ms (160-byte) frames with backpressure guard."""
        if not mulaw_bytes or not self.stream_sid or self._closed:
            return

        self._is_speaking = True
        frames = chunk_mulaw_frames(mulaw_bytes, chunk_size=160)
        start_ts = time.monotonic()
        max_lag_sec = settings.BACKPRESSURE_MAX_MS / 1000.0

        try:
            for idx, frame in enumerate(frames):
                if self._closed:
                    break

                # Backpressure guard: drop stale frames if network jitter causes >300ms lag
                expected_ts = start_ts + (idx * 0.020)
                lag = time.monotonic() - expected_ts
                if lag > max_lag_sec:
                    logger.warning(
                        "Call %s backpressure lag %.0fms > %dms; dropping remaining frames",
                        self.call_sid,
                        lag * 1000,
                        settings.BACKPRESSURE_MAX_MS,
                    )
                    break

                payload_b64 = base64.b64encode(frame).decode("ascii")
                await self.ws.send_json(
                    {
                        "event": "media",
                        "streamSid": self.stream_sid,
                        "media": {"payload": payload_b64},
                    }
                )
                sleep_time = expected_ts + 0.020 - time.monotonic()
                if sleep_time > 0:
                    await asyncio.sleep(sleep_time)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Media send stopped for %s: %s", self.call_sid, exc)
        finally:
            self._is_speaking = False
            self._last_activity_ts = time.monotonic()

    async def _cancel_active_tts(self) -> None:
        """Interrupt active TTS playback and send Twilio 'clear' event for barge-in."""
        if self._tts_task and not self._tts_task.done():
            self._tts_task.cancel()
            try:
                await self._tts_task
            except asyncio.CancelledError:
                pass
        self._is_speaking = False
        if self.stream_sid and not self._closed:
            try:
                await self.ws.send_json({"event": "clear", "streamSid": self.stream_sid})
            except Exception:
                pass

    def _start_tts_task(self, mulaw_bytes: bytes) -> None:
        if self._tts_task and not self._tts_task.done():
            self._tts_task.cancel()
        self._tts_task = asyncio.create_task(self._send_media_frames(mulaw_bytes))

    async def _try_verbal_verification(self, transcript: str) -> bool:
        """Attempt two-factor verbal verification (Student ID + DOB) from user transcript."""
        if not self.session or self.session.verified:
            return False

        id_match = _STUDENT_ID_RE.search(transcript)
        dob_match = _DOB_RE.search(transcript)
        if not (id_match and dob_match):
            return False

        candidate_id = f"STU-{id_match.group(1)}"
        normalized_dob = _normalize_dob(dob_match.group(1))
        if not normalized_dob:
            return False

        ok = await verify_student_dob(candidate_id, normalized_dob)
        if ok:
            self.session.verified = True
            self.session.student_id = candidate_id
            await update_call_status(
                self.call_sid,
                status="in-progress",
                verified=True,
                student_id=candidate_id,
            )
            logger.info("Call %s verified caller as %s", self.call_sid, mask_student_id(candidate_id))
            return True
        return False

    async def _handle_utterance(self, utterance_pcm: bytes, vad_end_ts: str) -> None:
        """Run STT -> Verification -> LLM -> TTS pipeline with 1.1s filler timer."""
        if not self.session or self._closed:
            return

        turn_t0 = time.perf_counter()
        filler_sent = asyncio.Event()

        async def _filler_timer() -> None:
            try:
                await asyncio.sleep(settings.FILLER_DELAY_SEC)
                if not self._closed and not self._is_speaking:
                    clip = "filler_hi" if self.session and self.session.language == "hi" else "filler_en"
                    filler_audio = load_cached_audio(clip)
                    if filler_audio:
                        filler_sent.set()
                        self._start_tts_task(filler_audio)
            except asyncio.CancelledError:
                pass

        filler_task = asyncio.create_task(_filler_timer())

        try:
            # 1. STT
            stt_res = await self.stt.transcribe(utterance_pcm)
            if not stt_res.transcript:
                filler_task.cancel()
                prompt = (
                    "माफ कीजिए, आपकी आवाज़ स्पष्ट नहीं थी। कृपया दोबारा बोलें।"
                    if self.session.language == "hi"
                    else "Sorry, I didn't catch that clearly. Could you please repeat?"
                )
                tts_res = await self.tts.synthesize(prompt, lang=self.session.language)
                self._start_tts_task(tts_res.mulaw_audio)
                return

            logger.info(
                "Call %s [USER %s]: %s (stt=%.0fms)",
                self.call_sid,
                stt_res.language_detected,
                redact_pii_for_log(stt_res.transcript),
                stt_res.latency_ms,
            )

            self._turn_index += 1
            await insert_call_turn(
                call_id=self.call_sid,
                turn_index=self._turn_index,
                speaker="user",
                language_detected=stt_res.language_detected,
                transcript_text=redact_pii_for_log(stt_res.transcript),
                vad_end_ts=vad_end_ts,
                stt_latency_ms=stt_res.latency_ms,
            )

            # 2. Check verbal verification if unverified
            await self._try_verbal_verification(stt_res.transcript)

            # 3. LLM reasoning
            llm_res = await self.llm.generate_reply(stt_res.transcript, self.session)
            if llm_res.needs_callback:
                self._outcome = "callback_requested"
                await create_callback(
                    phone_number="inbound-caller",
                    reason=redact_pii_for_log(stt_res.transcript),
                    call_id=self.call_sid,
                    student_id=self.session.student_id,
                )
            elif self.session.verified:
                self._outcome = "due_acknowledged"

            # 4. TTS synthesis
            tts_res = await self.tts.synthesize(llm_res.reply_text, lang=llm_res.language)
            filler_task.cancel()

            total_ms = round((time.perf_counter() - turn_t0) * 1000, 2)
            logger.info(
                "Call %s [AI %s/%s]: %s (llm_ttft=%.0fms, tts=%.0fms, total=%.0fms)",
                self.call_sid,
                llm_res.provider,
                tts_res.provider,
                redact_pii_for_log(llm_res.reply_text),
                llm_res.ttft_ms,
                tts_res.latency_ms,
                total_ms,
            )

            self._turn_index += 1
            await insert_call_turn(
                call_id=self.call_sid,
                turn_index=self._turn_index,
                speaker="ai",
                language_detected=llm_res.language,
                transcript_text=redact_pii_for_log(llm_res.reply_text),
                llm_ttft_ms=llm_res.ttft_ms,
                tts_latency_ms=tts_res.latency_ms,
                total_turn_latency_ms=total_ms,
            )

            # If a filler is still playing, cancel it cleanly before main reply
            if filler_sent.is_set() and self._is_speaking:
                await self._cancel_active_tts()

            self._start_tts_task(tts_res.mulaw_audio)
        except asyncio.CancelledError:
            filler_task.cancel()
            raise
        except Exception as exc:
            filler_task.cancel()
            logger.exception("Call %s turn error: %s", self.call_sid, exc)
            fallback_audio = load_cached_audio("apology_en")
            if fallback_audio:
                self._start_tts_task(fallback_audio)
        finally:
            self._last_activity_ts = time.monotonic()

    async def _silence_monitor(self) -> None:
        """Prompt after 5s of silence; hang up cleanly after 2 consecutive timeouts."""
        try:
            while not self._closed:
                await asyncio.sleep(0.5)
                if self._is_speaking or (self._processing_task and not self._processing_task.done()):
                    self._last_activity_ts = time.monotonic()
                    continue

                idle_sec = time.monotonic() - self._last_activity_ts
                if idle_sec >= settings.SILENCE_PROMPT_SEC:
                    self._silence_timeouts += 1
                    self._last_activity_ts = time.monotonic()

                    if self._silence_timeouts > settings.MAX_SILENCE_PROMPTS:
                        logger.info("Call %s closing after %d silence timeouts", self.call_sid, self._silence_timeouts)
                        goodbye = load_cached_audio("goodbye_bilingual")
                        if goodbye:
                            await self._send_media_frames(goodbye)
                        self._outcome = "dropped"
                        await self.close()
                        break

                    prompt_audio = load_cached_audio("silence_prompt")
                    if prompt_audio:
                        self._start_tts_task(prompt_audio)
        except asyncio.CancelledError:
            pass

    async def close(self) -> None:
        """Clean up tasks, persist final call status, and close WebSocket."""
        if self._closed:
            return
        self._closed = True

        for task in (self._silence_task, self._tts_task, self._processing_task):
            if task and not task.done():
                task.cancel()

        if self.call_sid:
            await update_call_status(
                self.call_sid,
                status="completed",
                outcome=self._outcome,
                ended_at=_utc_now_iso(),
            )
        try:
            await self.ws.close()
        except Exception:
            pass

    async def run(self) -> None:
        """Main Twilio WebSocket event loop (start, media, stop)."""
        await self.ws.accept()
        try:
            while not self._closed:
                raw = await self.ws.receive_text()
                msg: dict[str, Any] = json.loads(raw)
                event = msg.get("event")

                if event == "start":
                    start_info = msg.get("start", {})
                    self.stream_sid = start_info.get("streamSid", "")
                    self.call_sid = start_info.get("callSid") or f"CALL-{uuid.uuid4().hex[:12]}"
                    custom = start_info.get("customParameters") or {}
                    direction = custom.get("direction", "inbound")
                    student_id = custom.get("student_id")
                    verified = str(custom.get("verified", "false")).lower() == "true"

                    self.session = CallSessionState(
                        call_id=self.call_sid,
                        direction=direction,
                        verified=verified,
                        student_id=student_id,
                    )
                    self._last_activity_ts = time.monotonic()
                    self._silence_task = asyncio.create_task(self._silence_monitor())

                    await update_call_status(
                        self.call_sid,
                        status="in-progress",
                        answered_at=_utc_now_iso(),
                    )

                    # Play pre-cached welcome greeting immediately on start (or outbound fee summary)
                    if direction == "outbound" and student_id:
                        student = await get_student_by_id(student_id)
                        if student:
                            total = float(student["pending_fee"]) + float(student["mess_due"]) + float(student["late_fee"])
                            lang = student.get("preferred_language", "en")
                            self.session.language = lang
                            if lang == "hi":
                                msg_text = (
                                    f"नमस्ते {student['name']} जी, यह हॉस्टल एडमिनिस्ट्रेशन की ओर से एक रिमाइंडर कॉल है। "
                                    f"आपकी कुल बकाया फीस {total:.0f} रुपये है जिसकी अंतिम तिथि {student['due_date']} है। "
                                    "क्या आपको भुगतान के तरीकों के बारे में कोई जानकारी चाहिए?"
                                )
                            else:
                                msg_text = (
                                    f"Hello {student['name']}, this is a reminder from Hostel Administration. "
                                    f"Your total pending hostel and mess fee is {total:.0f} rupees, due by {student['due_date']}. "
                                    "Would you like help with payment options or any questions?"
                                )
                            tts_res = await self.tts.synthesize(msg_text, lang=lang)
                            if tts_res.mulaw_audio:
                                self._start_tts_task(tts_res.mulaw_audio)
                                continue

                    greeting = load_cached_audio("greeting_bilingual")
                    if greeting:
                        self._start_tts_task(greeting)

                elif event == "media":
                    payload = msg.get("media", {}).get("payload", "")
                    if not payload:
                        continue
                    mulaw_bytes = base64.b64decode(payload)
                    vad_event, utterance_pcm = self.vad.process_mulaw(mulaw_bytes)

                    if vad_event == VADEvent.SPEECH_START:
                        self._silence_timeouts = 0
                        self._last_activity_ts = time.monotonic()
                        if self._is_speaking:
                            logger.info("Call %s barge-in detected; clearing TTS stream", self.call_sid)
                            await self._cancel_active_tts()

                    elif vad_event == VADEvent.SPEECH_END and utterance_pcm:
                        self._silence_timeouts = 0
                        self._last_activity_ts = time.monotonic()
                        if self._processing_task and not self._processing_task.done():
                            self._processing_task.cancel()
                        self._processing_task = asyncio.create_task(
                            self._handle_utterance(utterance_pcm, _utc_now_iso())
                        )

                elif event == "stop":
                    logger.info("Call %s received Twilio stop event", self.call_sid)
                    await self.close()
                    break

        except WebSocketDisconnect:
            logger.info("Call %s WebSocket disconnected", self.call_sid)
            await self.close()
        except Exception as exc:
            logger.exception("Call %s WebSocket error: %s", self.call_sid, exc)
            if self.call_sid:
                await update_call_status(
                    self.call_sid,
                    status="failed",
                    error_trace=str(exc),
                    ended_at=_utc_now_iso(),
                )
            await self.close()


async def handle_media_stream(websocket: WebSocket) -> None:
    """Entrypoint for FastAPI /media-stream WebSocket route."""
    session = TwilioMediaSession(websocket)
    await session.run()
