"""Parallel outbound dialer worker with idempotency, Semaphore(5), and exponential-backoff retries."""

import asyncio
import csv
import io
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from twilio.base.exceptions import TwilioRestException
from twilio.rest import Client as TwilioClient

from app.config import settings
from app.db.database import (
    claim_next_outbound_call,
    enqueue_outbound_call,
    get_db,
    get_student_by_id,
    update_call_status,
)
from app.db.models import mask_student_id

logger = logging.getLogger("voice_agent.outbound")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_campaign_csv(csv_bytes: bytes, default_campaign_id: Optional[str] = None) -> tuple[str, list[str]]:
    """
    Parse an uploaded CSV containing a `student_id` column (and optional `campaign_id`).
    Returns (campaign_id, deduplicated_student_ids).
    """
    text = csv_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    student_ids: list[str] = []
    seen: set[str] = set()
    campaign_id = default_campaign_id or f"camp-{_utc_now().strftime('%Y%m%d-%H%M%S')}"

    for row in reader:
        norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        if not default_campaign_id and norm.get("campaign_id"):
            campaign_id = norm["campaign_id"]
        sid = norm.get("student_id")
        if sid and sid not in seen:
            seen.add(sid)
            student_ids.append(sid)

    return campaign_id, student_ids


async def trigger_campaign(
    campaign_id: str,
    student_ids: list[str],
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Idempotently enqueue outbound calls for a campaign using deterministic
    idempotency_key = '{campaign_id}:{student_id}'.
    """
    queued_call_ids: list[str] = []
    skipped_duplicates: list[str] = []
    missing_students: list[str] = []

    for raw_sid in student_ids:
        sid = raw_sid.strip()
        if not sid:
            continue
        student = await get_student_by_id(sid, db_path=db_path)
        if not student:
            missing_students.append(sid)
            continue

        idempotency_key = f"{campaign_id}:{student['student_id']}"
        call_id = f"OUT-{uuid.uuid4().hex[:12]}"
        inserted, result = await enqueue_outbound_call(
            call_id=call_id,
            idempotency_key=idempotency_key,
            phone_number=student["phone_number"],
            student_id=student["student_id"],
            db_path=db_path,
        )
        if inserted:
            queued_call_ids.append(result)
        else:
            skipped_duplicates.append(student["student_id"])

    return {
        "campaign_id": campaign_id,
        "queued_count": len(queued_call_ids),
        "duplicate_skipped_count": len(skipped_duplicates),
        "missing_students": missing_students,
        "queued_call_ids": queued_call_ids,
    }


async def handle_status_callback(
    call_id: str,
    call_status: str,
    error_message: Optional[str] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Process Twilio StatusCallback webhook:
    - Records answered_at / ended_at
    - Schedules exponential-backoff retries up to MAX_RETRIES on busy/no-answer/failed
    """
    normalized = call_status.strip().lower()
    now = _utc_now()
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    if normalized in ("ringing", "initiated", "queued"):
        await update_call_status(call_id, status="ringing", db_path=db_path)
        return {"call_id": call_id, "status": "ringing", "retry_scheduled": False}

    if normalized in ("in-progress", "answered"):
        await update_call_status(
            call_id,
            status="in-progress",
            answered_at=now_iso,
            db_path=db_path,
        )
        return {"call_id": call_id, "status": "in-progress", "retry_scheduled": False}

    if normalized == "completed":
        await update_call_status(
            call_id,
            status="completed",
            ended_at=now_iso,
            db_path=db_path,
        )
        return {"call_id": call_id, "status": "completed", "retry_scheduled": False}

    # Failure / retryable states: busy, no-answer, failed, canceled
    target_status = "no-answer" if normalized in ("busy", "no-answer") else "failed"

    async with get_db(db_path) as db:
        cur = await db.execute(
            "SELECT retry_count FROM calls WHERE call_id = ?;",
            (call_id,),
        )
        row = await cur.fetchone()
        current_retries = int(row["retry_count"]) if row else 0

    if current_retries < settings.MAX_RETRIES:
        next_retry_count = current_retries + 1
        delay_sec = settings.RETRY_BASE_DELAY_SEC * (2 ** current_retries)
        next_retry_at = (now + timedelta(seconds=delay_sec)).strftime("%Y-%m-%dT%H:%M:%SZ")
        await update_call_status(
            call_id,
            status=target_status,
            retry_count=next_retry_count,
            next_retry_at=next_retry_at,
            error_trace=error_message or f"Twilio status: {normalized}",
            db_path=db_path,
        )
        logger.info(
            "Scheduled retry %d/%d for %s at %s (delay=%ds)",
            next_retry_count,
            settings.MAX_RETRIES,
            call_id,
            next_retry_at,
            delay_sec,
        )
        return {
            "call_id": call_id,
            "status": target_status,
            "retry_scheduled": True,
            "retry_count": next_retry_count,
            "next_retry_at": next_retry_at,
        }

    # Exhausted max retries
    await update_call_status(
        call_id,
        status="failed",
        outcome="dropped",
        ended_at=now_iso,
        error_trace=error_message or f"Max retries ({settings.MAX_RETRIES}) exhausted: {normalized}",
        db_path=db_path,
    )
    return {"call_id": call_id, "status": "failed", "retry_scheduled": False}


class OutboundDialerWorker:
    """
    Semaphore-bounded parallel dialer (asyncio.Semaphore(5)) using atomic
    SQLite BEGIN IMMEDIATE row-claiming.
    """

    def __init__(self, concurrency: Optional[int] = None, db_path: Optional[str] = None) -> None:
        self.concurrency = concurrency or settings.OUTBOUND_CONCURRENCY
        self.semaphore = asyncio.Semaphore(self.concurrency)
        self.db_path = db_path
        self._running = False

    def _dial_via_twilio(self, to_number: str, student_id: str, local_call_id: str) -> str:
        """Initiate an outbound call via Twilio REST API (blocking; run via asyncio.to_thread)."""
        if not (settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN and settings.TWILIO_PHONE_NUMBER):
            raise RuntimeError("Twilio credentials not configured in .env")

        base = settings.PUBLIC_BASE_URL.rstrip("/")
        outbound_url = f"{base}/voice/outbound?student_id={student_id}&local_call_id={local_call_id}"
        client = TwilioClient(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
        try:
            call = client.calls.create(
                to=to_number,
                from_=settings.TWILIO_PHONE_NUMBER,
                url=outbound_url,
                method="POST",
                status_callback=f"{base}/voice/status?local_call_id={local_call_id}",
                status_callback_method="POST",
                status_callback_event=["initiated", "ringing", "answered", "completed"],
            )
        except TwilioRestException as exc:
            if "limited parameter access" in str(exc).lower() or exc.status == 400:
                logger.warning("Twilio trial parameter restriction hit; retrying with basic (to, from_, url)")
                call = client.calls.create(
                    to=to_number,
                    from_=settings.TWILIO_PHONE_NUMBER,
                    url=outbound_url,
                )
            else:
                raise
        return str(call.sid)

    async def _dial_single_call(self, call_row: dict[str, Any]) -> None:
        call_id = call_row["call_id"]
        student_id = call_row["student_id"]

        async with self.semaphore:
            student = await get_student_by_id(student_id, db_path=self.db_path)
            if not student:
                await update_call_status(
                    call_id,
                    status="failed",
                    outcome="dropped",
                    error_trace="Student record not found",
                    ended_at=_utc_now_iso(),
                    db_path=self.db_path,
                )
                return

            try:
                twilio_sid = await asyncio.to_thread(
                    self._dial_via_twilio,
                    student["phone_number"],
                    student_id,
                    call_id,
                )
                await update_call_status(
                    call_id,
                    status="ringing",
                    error_trace=f"Twilio CallSid: {twilio_sid}",
                    db_path=self.db_path,
                )
                logger.info(
                    "Dialed outbound %s for %s (Twilio SID: %s)",
                    call_id,
                    mask_student_id(student_id),
                    twilio_sid,
                )
            except Exception as exc:
                logger.warning("Outbound dial failed for %s: %s", call_id, exc)
                await handle_status_callback(
                    call_id=call_id,
                    call_status="failed",
                    error_message=str(exc),
                    db_path=self.db_path,
                )

    async def run_pending(self, max_batch: int = 50) -> int:
        """
        Atomically claim and dial all currently queued/retry-due outbound calls
        using Semaphore(5) concurrency. Returns number of calls dispatched.
        """
        if self._running:
            return 0
        self._running = True
        tasks: list[asyncio.Task[None]] = []
        try:
            for _ in range(max_batch):
                claimed = await claim_next_outbound_call(db_path=self.db_path)
                if not claimed:
                    break
                tasks.append(asyncio.create_task(self._dial_single_call(claimed)))

            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            return len(tasks)
        finally:
            self._running = False


outbound_worker = OutboundDialerWorker()
