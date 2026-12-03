"""Async SQLite database layer with WAL mode, atomic row-locking, and telemetry helpers."""

import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Optional

import aiosqlite

from app.config import settings
from app.db.models import SCHEMA_SQL, hash_dob, mask_phone


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_db_path(db_path: Optional[str] = None) -> str:
    return db_path or settings.DATABASE_PATH


@asynccontextmanager
async def get_db(db_path: Optional[str] = None) -> AsyncIterator[aiosqlite.Connection]:
    """Yield an async SQLite connection configured with WAL mode and Row factory."""
    conn = await aiosqlite.connect(_resolve_db_path(db_path))
    conn.row_factory = aiosqlite.Row
    try:
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA busy_timeout=5000;")
        await conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
    finally:
        await conn.close()


def get_sync_connection(db_path: Optional[str] = None) -> sqlite3.Connection:
    """Return a synchronous SQLite connection with WAL mode enabled."""
    conn = sqlite3.connect(_resolve_db_path(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


async def init_db(db_path: Optional[str] = None) -> None:
    """Initialize database schema and indexes with WAL mode enabled."""
    async with get_db(db_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.commit()


# ---------------------------------------------------------------------------
# Atomic Row-Locking Helpers (Parallel Outbound Engine)
# ---------------------------------------------------------------------------

async def claim_next_outbound_call(
    max_retries: Optional[int] = None,
    db_path: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """
    Atomically claim the next eligible outbound call using BEGIN IMMEDIATE.
    Transitions the row to status='locked' so concurrent workers never double-dial.
    """
    retries_limit = max_retries if max_retries is not None else settings.MAX_RETRIES
    now_iso = _utc_now_iso()

    async with get_db(db_path) as db:
        await db.execute("BEGIN IMMEDIATE;")
        try:
            cursor = await db.execute(
                """
                SELECT * FROM calls
                WHERE direction = 'outbound'
                  AND (
                        status = 'queued'
                        OR (
                            status IN ('no-answer', 'failed')
                            AND retry_count < ?
                            AND next_retry_at IS NOT NULL
                            AND next_retry_at <= ?
                        )
                  )
                ORDER BY created_at ASC
                LIMIT 1;
                """,
                (retries_limit, now_iso),
            )
            row = await cursor.fetchone()
            if row is None:
                await db.execute("ROLLBACK;")
                return None

            call_id = row["call_id"]
            await db.execute(
                "UPDATE calls SET status = 'locked' WHERE call_id = ?;",
                (call_id,),
            )
            await db.commit()
            result = dict(row)
            result["status"] = "locked"
            return result
        except Exception:
            await db.execute("ROLLBACK;")
            raise


async def claim_specific_call(call_id: str, db_path: Optional[str] = None) -> bool:
    """Atomically lock a specific queued call by call_id using BEGIN IMMEDIATE."""
    async with get_db(db_path) as db:
        await db.execute("BEGIN IMMEDIATE;")
        try:
            cursor = await db.execute(
                """
                UPDATE calls
                SET status = 'locked'
                WHERE call_id = ? AND status = 'queued';
                """,
                (call_id,),
            )
            claimed = cursor.rowcount == 1
            await db.commit()
            return claimed
        except Exception:
            await db.execute("ROLLBACK;")
            raise


# ---------------------------------------------------------------------------
# Outbound Enqueue & Idempotency
# ---------------------------------------------------------------------------

async def enqueue_outbound_call(
    call_id: str,
    idempotency_key: str,
    phone_number: str,
    student_id: str,
    db_path: Optional[str] = None,
) -> tuple[bool, str]:
    """
    Insert a queued outbound call with deterministic idempotency_key.
    Returns (True, call_id) if inserted, or (False, 'duplicate') if key already exists.
    """
    masked = mask_phone(phone_number)
    async with get_db(db_path) as db:
        try:
            await db.execute(
                """
                INSERT INTO calls (
                    call_id, idempotency_key, direction, caller_number,
                    student_id, verified, status
                ) VALUES (?, ?, 'outbound', ?, ?, 1, 'queued');
                """,
                (call_id, idempotency_key, masked, student_id),
            )
            await db.commit()
            return True, call_id
        except aiosqlite.IntegrityError:
            return False, "duplicate"


# ---------------------------------------------------------------------------
# Student & FAQ Lookups
# ---------------------------------------------------------------------------

async def get_student_by_id(
    student_id: str,
    db_path: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Fetch a single student record by student_id."""
    async with get_db(db_path) as db:
        cursor = await db.execute(
            "SELECT * FROM students WHERE LOWER(student_id) = LOWER(?);",
            (student_id.strip(),),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def get_student_by_phone(
    phone_number: str,
    db_path: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Fetch a student record by phone number (matches full or last 10 digits)."""
    cleaned = phone_number.strip()
    last_10 = cleaned[-10:] if len(cleaned) >= 10 else cleaned
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            SELECT * FROM students
            WHERE phone_number = ? OR phone_number LIKE ?
            LIMIT 1;
            """,
            (cleaned, f"%{last_10}"),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def verify_student_dob(
    student_id: str,
    dob: str,
    db_path: Optional[str] = None,
) -> bool:
    """Verify a student's Date of Birth against the stored salted SHA-256 hash."""
    student = await get_student_by_id(student_id, db_path=db_path)
    if not student:
        return False
    expected_hash = hash_dob(dob, settings.DOB_HASH_SALT)
    return student["dob_hash"] == expected_hash


async def get_all_faqs(db_path: Optional[str] = None) -> list[dict[str, Any]]:
    """Return all bilingual FAQ rows."""
    async with get_db(db_path) as db:
        cursor = await db.execute("SELECT * FROM faqs ORDER BY faq_id ASC;")
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Call, Turn & Callback Telemetry Helpers
# ---------------------------------------------------------------------------

async def create_call(
    call_id: str,
    direction: str,
    caller_number: str,
    student_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    verified: bool = False,
    status: str = "in-progress",
    db_path: Optional[str] = None,
) -> None:
    """Insert a new call record (masking caller_number)."""
    masked = mask_phone(caller_number)
    async with get_db(db_path) as db:
        await db.execute(
            """
            INSERT INTO calls (
                call_id, idempotency_key, direction, caller_number,
                student_id, verified, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (call_id, idempotency_key, direction, masked, student_id, int(verified), status),
        )
        await db.commit()


async def update_call_status(
    call_id: str,
    status: str,
    outcome: Optional[str] = None,
    verified: Optional[bool] = None,
    student_id: Optional[str] = None,
    retry_count: Optional[int] = None,
    next_retry_at: Optional[str] = None,
    answered_at: Optional[str] = None,
    ended_at: Optional[str] = None,
    error_trace: Optional[str] = None,
    db_path: Optional[str] = None,
) -> None:
    """Update status and optional telemetry fields on a call record."""
    fields: list[str] = ["status = ?"]
    params: list[Any] = [status]

    optional_updates = {
        "outcome": outcome,
        "verified": int(verified) if verified is not None else None,
        "student_id": student_id,
        "retry_count": retry_count,
        "next_retry_at": next_retry_at,
        "answered_at": answered_at,
        "ended_at": ended_at,
        "error_trace": error_trace,
    }
    for col, val in optional_updates.items():
        if val is not None:
            fields.append(f"{col} = ?")
            params.append(val)

    params.append(call_id)
    query = f"UPDATE calls SET {', '.join(fields)} WHERE call_id = ?;"

    async with get_db(db_path) as db:
        await db.execute(query, params)
        await db.commit()


async def insert_call_turn(
    call_id: str,
    turn_index: int,
    speaker: str,
    transcript_text: str,
    language_detected: Optional[str] = None,
    vad_end_ts: Optional[str] = None,
    stt_latency_ms: Optional[float] = None,
    llm_ttft_ms: Optional[float] = None,
    tts_latency_ms: Optional[float] = None,
    total_turn_latency_ms: Optional[float] = None,
    db_path: Optional[str] = None,
) -> None:
    """Persist a single conversation turn with stage latency metrics."""
    async with get_db(db_path) as db:
        await db.execute(
            """
            INSERT INTO call_turns (
                call_id, turn_index, speaker, language_detected, transcript_text,
                vad_end_ts, stt_latency_ms, llm_ttft_ms, tts_latency_ms, total_turn_latency_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                call_id,
                turn_index,
                speaker,
                language_detected,
                transcript_text,
                vad_end_ts,
                stt_latency_ms,
                llm_ttft_ms,
                tts_latency_ms,
                total_turn_latency_ms,
            ),
        )
        await db.commit()


async def create_callback(
    phone_number: str,
    reason: str,
    call_id: Optional[str] = None,
    student_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> int:
    """Log a human callback request and return its callback_id."""
    masked = mask_phone(phone_number)
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            INSERT INTO callbacks (call_id, student_id, phone_number, reason, status)
            VALUES (?, ?, ?, ?, 'open');
            """,
            (call_id, student_id, masked, reason),
        )
        await db.commit()
        return cursor.lastrowid or 0


async def list_calls(
    direction: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Return recent calls with optional direction/status filters."""
    clauses: list[str] = []
    params: list[Any] = []
    if direction:
        clauses.append("direction = ?")
        params.append(direction)
    if status:
        clauses.append("status = ?")
        params.append(status)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)

    async with get_db(db_path) as db:
        cursor = await db.execute(
            f"SELECT * FROM calls {where_sql} ORDER BY created_at DESC LIMIT ?;",
            params,
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def get_call_with_turns(
    call_id: str,
    db_path: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Return a call record along with its ordered conversation turns."""
    async with get_db(db_path) as db:
        call_cur = await db.execute("SELECT * FROM calls WHERE call_id = ?;", (call_id,))
        call_row = await call_cur.fetchone()
        if not call_row:
            return None

        turns_cur = await db.execute(
            "SELECT * FROM call_turns WHERE call_id = ? ORDER BY turn_index ASC;",
            (call_id,),
        )
        turns_rows = await turns_cur.fetchall()
        data = dict(call_row)
        data["turns"] = [dict(t) for t in turns_rows]
        return data


async def list_callbacks(
    status: Optional[str] = None,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Return callback tickets ordered newest-first."""
    async with get_db(db_path) as db:
        if status:
            cursor = await db.execute(
                "SELECT * FROM callbacks WHERE status = ? ORDER BY created_at DESC LIMIT ?;",
                (status, limit),
            )
        else:
            cursor = await db.execute(
                "SELECT * FROM callbacks ORDER BY created_at DESC LIMIT ?;",
                (limit,),
            )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]
