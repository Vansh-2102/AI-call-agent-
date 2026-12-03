"""SQLite schema definitions, Pydantic data models, and PII hashing/masking helpers."""

import hashlib
from typing import Literal, Optional
from pydantic import BaseModel


# ---------------------------------------------------------------------------
# Security & PII Helpers
# ---------------------------------------------------------------------------

def hash_dob(dob: str, salt: str) -> str:
    """Return salted SHA-256 hex digest for a student's Date of Birth (YYYY-MM-DD)."""
    normalized = dob.strip()
    payload = f"{salt}:{normalized}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def mask_phone(phone: str) -> str:
    """Mask phone number for logs/UI (e.g., +919876543210 -> +91******3210)."""
    cleaned = phone.strip()
    if len(cleaned) <= 4:
        return "****"
    if len(cleaned) <= 7:
        return "*" * (len(cleaned) - 4) + cleaned[-4:]
    prefix = cleaned[:3] if cleaned.startswith("+") else ""
    visible_tail = cleaned[-4:]
    masked_len = max(4, len(cleaned) - len(prefix) - 4)
    return f"{prefix}{'*' * masked_len}{visible_tail}"


def mask_student_id(student_id: str) -> str:
    """Mask student ID for logs/UI (e.g., STU-1042 -> STU-**42)."""
    cleaned = student_id.strip()
    if len(cleaned) <= 2:
        return "**"
    if "-" in cleaned:
        prefix, rest = cleaned.split("-", 1)
        if len(rest) <= 2:
            return f"{prefix}-**"
        return f"{prefix}-{'*' * (len(rest) - 2)}{rest[-2:]}"
    return f"{'*' * (len(cleaned) - 2)}{cleaned[-2:]}"


# ---------------------------------------------------------------------------
# SQLite DDL Schema (WAL-compatible, with idempotency & telemetry indexes)
# ---------------------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS students (
    student_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone_number TEXT NOT NULL UNIQUE,
    dob_hash TEXT NOT NULL,
    hostel_block TEXT NOT NULL,
    room_number TEXT NOT NULL,
    pending_fee REAL NOT NULL DEFAULT 0.0,
    mess_due REAL NOT NULL DEFAULT 0.0,
    late_fee REAL NOT NULL DEFAULT 0.0,
    due_date TEXT NOT NULL,
    preferred_language TEXT NOT NULL DEFAULT 'en',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS faqs (
    faq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    question_en TEXT NOT NULL,
    answer_en TEXT NOT NULL,
    question_hi TEXT NOT NULL,
    answer_hi TEXT NOT NULL,
    keywords TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calls (
    call_id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE,
    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    caller_number TEXT NOT NULL,
    student_id TEXT,
    verified INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'locked', 'ringing', 'in-progress', 'completed', 'no-answer', 'failed')),
    retry_count INTEGER NOT NULL DEFAULT 0,
    next_retry_at TEXT,
    outcome TEXT CHECK (outcome IN ('due_acknowledged', 'callback_requested', 'faq_resolved', 'dropped') OR outcome IS NULL),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    answered_at TEXT,
    ended_at TEXT,
    error_trace TEXT,
    FOREIGN KEY (student_id) REFERENCES students(student_id)
);

CREATE TABLE IF NOT EXISTS call_turns (
    turn_id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    speaker TEXT NOT NULL CHECK (speaker IN ('user', 'ai', 'system')),
    language_detected TEXT,
    transcript_text TEXT NOT NULL,
    vad_end_ts TEXT,
    stt_latency_ms REAL,
    llm_ttft_ms REAL,
    tts_latency_ms REAL,
    total_turn_latency_ms REAL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (call_id) REFERENCES calls(call_id)
);

CREATE TABLE IF NOT EXISTS callbacks (
    callback_id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id TEXT,
    student_id TEXT,
    phone_number TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (call_id) REFERENCES calls(call_id),
    FOREIGN KEY (student_id) REFERENCES students(student_id)
);

CREATE INDEX IF NOT EXISTS idx_students_phone ON students(phone_number);
CREATE INDEX IF NOT EXISTS idx_calls_status_retry ON calls(status, next_retry_at);
CREATE INDEX IF NOT EXISTS idx_calls_idempotency ON calls(idempotency_key);
CREATE INDEX IF NOT EXISTS idx_call_turns_call_id ON call_turns(call_id, turn_index);
CREATE INDEX IF NOT EXISTS idx_callbacks_status ON callbacks(status);
"""


# ---------------------------------------------------------------------------
# Pydantic Domain Models
# ---------------------------------------------------------------------------

class StudentRecord(BaseModel):
    student_id: str
    name: str
    phone_number: str
    dob_hash: str
    hostel_block: str
    room_number: str
    pending_fee: float
    mess_due: float
    late_fee: float
    due_date: str
    preferred_language: str = "en"
    created_at: Optional[str] = None


class FAQRecord(BaseModel):
    faq_id: Optional[int] = None
    category: str
    question_en: str
    answer_en: str
    question_hi: str
    answer_hi: str
    keywords: str


class CallRecord(BaseModel):
    call_id: str
    idempotency_key: Optional[str] = None
    direction: Literal["inbound", "outbound"]
    caller_number: str
    student_id: Optional[str] = None
    verified: bool = False
    status: Literal["queued", "locked", "ringing", "in-progress", "completed", "no-answer", "failed"] = "queued"
    retry_count: int = 0
    next_retry_at: Optional[str] = None
    outcome: Optional[Literal["due_acknowledged", "callback_requested", "faq_resolved", "dropped"]] = None
    created_at: Optional[str] = None
    answered_at: Optional[str] = None
    ended_at: Optional[str] = None
    error_trace: Optional[str] = None


class CallTurnRecord(BaseModel):
    turn_id: Optional[int] = None
    call_id: str
    turn_index: int
    speaker: Literal["user", "ai", "system"]
    language_detected: Optional[str] = None
    transcript_text: str
    vad_end_ts: Optional[str] = None
    stt_latency_ms: Optional[float] = None
    llm_ttft_ms: Optional[float] = None
    tts_latency_ms: Optional[float] = None
    total_turn_latency_ms: Optional[float] = None
    created_at: Optional[str] = None


class CallbackRecord(BaseModel):
    callback_id: Optional[int] = None
    call_id: Optional[str] = None
    student_id: Optional[str] = None
    phone_number: str
    reason: str
    status: Literal["open", "resolved"] = "open"
    created_at: Optional[str] = None
