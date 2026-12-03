"""FastAPI media orchestrator: Twilio webhooks, WebSocket handler, outbound APIs, and Dashboard."""

from html import escape as xml_escape
import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncGenerator, Optional

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile, WebSocket
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.config import get_active_profile, set_active_use_case, settings
from app.db.database import (
    create_call,
    create_callback,
    get_all_faqs,
    get_call_with_turns,
    get_db,
    get_student_by_id,
    get_student_by_phone,
    init_db,
    insert_call_turn,
    list_callbacks,
    list_calls,
    update_call_status,
    verify_student_dob,
)
from app.db.models import hash_dob, mask_phone, mask_student_id
from app.pipeline.llm import CallSessionState, LLMService
from app.telephony.outbound_worker import (
    handle_status_callback,
    outbound_worker,
    parse_campaign_csv,
    trigger_campaign,
)
from app.telephony.twilio_handler import (
    _DOB_RE,
    _STUDENT_ID_RE,
    _normalize_dob,
    handle_media_stream,
    redact_pii_for_log,
    verify_twilio_signature,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
TRIAL_SESSIONS: dict[str, CallSessionState] = {}
TRIAL_TURN_COUNTERS: dict[str, int] = {}
_TRIAL_LLM = LLMService()


def _gather_twiml(say_text: str, action_url: str, lang: str = "en") -> str:
    """Build TwiML <Gather input='speech'> + <Say> for Twilio Limited Trial accounts."""
    gather_lang = "hi-IN" if lang == "hi" else "en-IN"
    safe_text = xml_escape(say_text)
    safe_action = xml_escape(action_url)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather input="speech" action="{safe_action}" method="POST" '
        f'speechTimeout="auto" language="{gather_lang}">'
        f'<Say voice="Polly.Aditi" language="{gather_lang}">{safe_text}</Say>'
        "</Gather>"
        '<Say voice="Polly.Aditi">We did not receive any input. Thank you for calling.</Say>'
        "</Response>"
    )


class CampaignTriggerRequest(BaseModel):
    campaign_id: Optional[str] = None
    student_ids: list[str]
    dial_immediately: bool = True


class FAQCreateRequest(BaseModel):
    category: str = "general"
    question_en: str
    answer_en: str
    question_hi: str = ""
    answer_hi: str = ""
    keywords: str = ""


class UseCaseRequest(BaseModel):
    use_case: str


BANK_SAMPLE_FAQS: list[dict[str, str]] = [
    {
        "category": "branch_timings",
        "question_en": "What are the bank branch working hours?",
        "answer_en": "Our bank branches are open Monday to Friday and on 1st, 3rd, and 5th Saturdays from 10:00 AM to 4:00 PM.",
        "question_hi": "बैंक शाखा खुलने का समय क्या है?",
        "answer_hi": "हमारी बैंक शाखाएं सोमवार से शुक्रवार और महीने के पहले, तीसरे और पांचवें शनिवार को सुबह 10:00 से शाम 4:00 बजे तक खुली रहती हैं।",
        "keywords": "branch,timing,hours,open,close,saturday,bank,samay",
    },
    {
        "category": "card_blocking",
        "question_en": "How do I block a lost or stolen debit/credit card?",
        "answer_en": "You can block your card immediately via Mobile Banking under 'Manage Cards', or request a human callback on this line for urgent card blocking.",
        "question_hi": "खोया या चोरी हुआ डेबिट/क्रेडिट कार्ड कैसे ब्लॉक करें?",
        "answer_hi": "आप मोबाइल बैंकिंग के 'Manage Cards' से तुरंत कार्ड ब्लॉक कर सकते हैं, या इसी कॉल पर कॉलबैक का अनुरोध कर सकते हैं।",
        "keywords": "block,lost,stolen,card,debit,credit,freeze",
    },
    {
        "category": "expiring_card",
        "question_en": "What should I do if my debit or credit card is expiring soon?",
        "answer_en": "A replacement card is automatically dispatched 30 days before expiry to your registered address. You can confirm your address via Mobile Banking.",
        "question_hi": "यदि मेरा कार्ड जल्द एक्सपायर होने वाला है तो क्या करूं?",
        "answer_hi": "एक्सपायरी से 30 दिन पहले नया कार्ड आपके पंजीकृत पते पर अपने आप भेज दिया जाता है।",
        "keywords": "expiring,expiry,renew,replacement,card,address",
    },
    {
        "category": "request_status",
        "question_en": "How do I check my KYC or service request status?",
        "answer_en": "You can track pending KYC documents or service requests in Mobile Banking under 'Track Requests', or verify your ID and DOB on this call.",
        "question_hi": "मैं अपने केवाईसी या सर्विस रिक्वेस्ट का स्टेटस कैसे देखूं?",
        "answer_hi": "आप मोबाइल बैंकिंग के 'Track Requests' में या इस कॉल पर अपनी आईडी और जन्मतिथि सत्यापित करके स्टेटस जान सकते हैं।",
        "keywords": "kyc,document,request,status,track,pending",
    },
]


def _build_ws_stream_url() -> str:
    base = settings.PUBLIC_BASE_URL.strip().rstrip("/")
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        ws_base = "ws://" + base[len("http://") :]
    elif base.startswith(("wss://", "ws://")):
        ws_base = base
    else:
        ws_base = f"wss://{base}"
    return f"{ws_base}/media-stream"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Ensure SQLite database and WAL mode are initialized on startup."""
    await init_db()
    yield


app = FastAPI(
    title="AI Bilingual Telephony Voice Agent",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/")
async def dashboard_home() -> FileResponse:
    """Serve the Outbound Trigger & Call Traceability Dashboard."""
    return FileResponse(STATIC_DIR / "dashboard.html")


@app.get("/health")
async def health() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Twilio Voice Webhooks & Media Stream WebSocket
# ---------------------------------------------------------------------------

@app.post("/voice/inbound", dependencies=[Depends(verify_twilio_signature)])
async def voice_inbound(request: Request) -> Response:
    """
    Twilio inbound voice webhook.
    Creates an initial `calls` record in SQLite and returns TwiML <Connect><Stream>.
    """
    form = await request.form()
    call_sid = str(form.get("CallSid") or f"CALL-{uuid.uuid4().hex[:12]}")
    caller_from = str(form.get("From") or "unknown")

    matched_student = await get_student_by_phone(caller_from)
    matched_id = matched_student["student_id"] if matched_student else None

    await create_call(
        call_id=call_sid,
        direction="inbound",
        caller_number=caller_from,
        student_id=matched_id,
        verified=False,
        status="in-progress",
    )

    if settings.TWILIO_TRIAL_TWIML_MODE:
        TRIAL_SESSIONS[call_sid] = CallSessionState(
            call_id=call_sid,
            direction="inbound",
            verified=False,
            student_id=matched_id,
        )
        TRIAL_TURN_COUNTERS[call_sid] = 0
        base = settings.PUBLIC_BASE_URL.strip().rstrip("/")
        action_url = f"{base}/voice/gather?call_id={call_sid}"
        profile = get_active_profile()
        twiml = _gather_twiml(profile["greeting_en"], action_url)
        return Response(content=twiml, media_type="application/xml")

    stream_url = _build_ws_stream_url()
    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        "<Connect>"
        f'<Stream url="{stream_url}">'
        '<Parameter name="direction" value="inbound" />'
        "</Stream>"
        "</Connect>"
        "</Response>"
    )
    return Response(content=twiml, media_type="application/xml")


@app.post("/voice/outbound", dependencies=[Depends(verify_twilio_signature)])
async def voice_outbound(
    request: Request,
    student_id: Optional[str] = Query(default=None),
    local_call_id: Optional[str] = Query(default=None),
) -> Response:
    """
    Twilio outbound voice webhook.
    Connects to /media-stream with outbound student_id & verified=true so the
    agent delivers the personalized fee reminder and stays live for bilingual Q&A.
    """
    form = await request.form()
    sid = student_id or str(form.get("student_id") or "")
    student = await get_student_by_id(sid) if sid else None

    if settings.TWILIO_TRIAL_TWIML_MODE:
        cid = local_call_id or str(form.get("CallSid") or f"OUT-{uuid.uuid4().hex[:10]}")
        lang = student.get("preferred_language", "en") if student else "en"
        TRIAL_SESSIONS[cid] = CallSessionState(
            call_id=cid,
            direction="outbound",
            verified=True,
            student_id=student["student_id"] if student else None,
            language=lang,
        )
        TRIAL_TURN_COUNTERS[cid] = 0
        await update_call_status(cid, status="in-progress")

        if student:
            total = float(student["pending_fee"]) + float(student["mess_due"]) + float(student["late_fee"])
            active_case = get_active_profile()["use_case"]
            if active_case == "bank":
                greeting = (
                    f"Hello {student['name']}, this is a courtesy call from Bank Customer Care. "
                    f"You have a pending card renewal or KYC document update due by {student['due_date']}. "
                    "Would you like help with branch timings, card blocking, or request status?"
                )
            elif active_case == "custom":
                greeting = (
                    f"Hello {student['name']}, this is an automated reminder call regarding your account "
                    f"item due by {student['due_date']} (amount {total:.0f}). How can I assist you today?"
                )
            elif lang == "hi":
                greeting = (
                    f"Namaste {student['name']} ji, yeh Hostel Administration ki taraf se fee reminder call hai. "
                    f"Aapki kul bakaya rashi {total:.0f} rupaye hai aur antim tithi {student['due_date']} hai. "
                    "Kya aapko payment ke tarikon ke baare mein koi jaankari chahiye?"
                )
            else:
                greeting = (
                    f"Hello {student['name']}, this is a reminder from Hostel Administration. "
                    f"Your total pending hostel and mess fee is {total:.0f} rupees, due by {student['due_date']}. "
                    "Would you like help with payment options or any questions?"
                )
        else:
            greeting = "Hello, this is Hostel Administration. How can I help you today?"

        base = settings.PUBLIC_BASE_URL.strip().rstrip("/")
        action_url = f"{base}/voice/gather?call_id={cid}"
        return Response(content=_gather_twiml(greeting, action_url, lang=lang), media_type="application/xml")

    stream_url = _build_ws_stream_url()
    safe_sid = student["student_id"] if student else sid
    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        "<Connect>"
        f'<Stream url="{stream_url}">'
        '<Parameter name="direction" value="outbound" />'
        f'<Parameter name="student_id" value="{safe_sid}" />'
        '<Parameter name="verified" value="true" />'
        f'<Parameter name="local_call_id" value="{local_call_id or ""}" />'
        "</Stream>"
        "</Connect>"
        "</Response>"
    )
    return Response(content=twiml, media_type="application/xml")


@app.post("/voice/gather", dependencies=[Depends(verify_twilio_signature)])
async def voice_gather(
    request: Request,
    call_id: Optional[str] = Query(default=None),
) -> Response:
    """
    Twilio <Gather input='speech'> turn handler for Free Limited Trial accounts
    (works over real PSTN calls without Media Streams WebSockets).
    """
    form = await request.form()
    cid = call_id or str(form.get("CallSid") or "")
    speech_result = str(form.get("SpeechResult") or "").strip()
    session = TRIAL_SESSIONS.get(cid)
    if not session:
        session = CallSessionState(call_id=cid or "trial-call", direction="inbound", verified=False)
        if cid:
            TRIAL_SESSIONS[cid] = session

    if not speech_result:
        base = settings.PUBLIC_BASE_URL.strip().rstrip("/")
        return Response(
            content=_gather_twiml(
                "Sorry, I didn't catch that. Could you please repeat?",
                f"{base}/voice/gather?call_id={cid}",
                lang=session.language,
            ),
            media_type="application/xml",
        )

    # Verbal 2FA check if unverified
    if not session.verified:
        id_match = _STUDENT_ID_RE.search(speech_result)
        dob_match = _DOB_RE.search(speech_result)
        if id_match and dob_match:
            candidate_id = f"STU-{id_match.group(1)}"
            norm_dob = _normalize_dob(dob_match.group(1))
            if norm_dob and await verify_student_dob(candidate_id, norm_dob):
                session.verified = True
                session.student_id = candidate_id
                await update_call_status(cid, status="in-progress", verified=True, student_id=candidate_id)

    t0 = time.perf_counter()
    llm_res = await _TRIAL_LLM.generate_reply(speech_result, session)
    total_ms = round((time.perf_counter() - t0) * 1000, 2)

    idx = TRIAL_TURN_COUNTERS.get(cid, 0) + 1
    try:
        await insert_call_turn(
            call_id=cid,
            turn_index=idx,
            speaker="user",
            language_detected=llm_res.language,
            transcript_text=redact_pii_for_log(speech_result),
        )
        idx += 1
        await insert_call_turn(
            call_id=cid,
            turn_index=idx,
            speaker="ai",
            language_detected=llm_res.language,
            transcript_text=redact_pii_for_log(llm_res.reply_text),
            llm_ttft_ms=llm_res.ttft_ms,
            total_turn_latency_ms=total_ms,
        )
        TRIAL_TURN_COUNTERS[cid] = idx
    except Exception:
        pass

    if llm_res.needs_callback:
        await create_callback(
            phone_number="trial-caller",
            reason=redact_pii_for_log(speech_result),
            call_id=cid,
            student_id=session.student_id,
        )

    base = settings.PUBLIC_BASE_URL.strip().rstrip("/")
    return Response(
        content=_gather_twiml(
            llm_res.reply_text,
            f"{base}/voice/gather?call_id={cid}",
            lang=llm_res.language,
        ),
        media_type="application/xml",
    )


@app.post("/voice/status", dependencies=[Depends(verify_twilio_signature)])
async def voice_status(
    request: Request,
    local_call_id: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    """
    Twilio StatusCallback webhook.
    Records answered_at/ended_at and schedules exponential-backoff retries on failure.
    """
    form = await request.form()
    call_id = local_call_id or str(form.get("CallSid") or "")
    call_status = str(form.get("CallStatus") or "completed")
    error_msg = form.get("ErrorMessage")

    if not call_id:
        raise HTTPException(status_code=400, detail="Missing CallSid or local_call_id")

    return await handle_status_callback(
        call_id=call_id,
        call_status=call_status,
        error_message=str(error_msg) if error_msg else None,
    )


@app.websocket("/media-stream")
async def media_stream_ws(websocket: WebSocket) -> None:
    """Bidirectional Twilio Media Streams WebSocket endpoint."""
    await handle_media_stream(websocket)


# ---------------------------------------------------------------------------
# Campaign & Call Traceability REST APIs
# ---------------------------------------------------------------------------

@app.post("/api/campaigns/trigger")
async def api_trigger_campaign(
    body: CampaignTriggerRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Trigger an idempotent outbound calling campaign for a list of student IDs."""
    campaign_id = body.campaign_id or f"camp-{uuid.uuid4().hex[:8]}"
    result = await trigger_campaign(campaign_id=campaign_id, student_ids=body.student_ids)
    if body.dial_immediately and result["queued_count"] > 0:
        background_tasks.add_task(outbound_worker.run_pending)
    return result


@app.post("/api/campaigns/upload-csv")
async def api_upload_campaign_csv(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    campaign_id: Optional[str] = Form(default=None),
    dial_immediately: bool = Form(default=True),
) -> dict[str, Any]:
    """Upload a CSV containing `student_id` rows to trigger an idempotent outbound campaign."""
    content = await file.read()
    resolved_campaign, student_ids = parse_campaign_csv(content, default_campaign_id=campaign_id)
    if not student_ids:
        raise HTTPException(status_code=400, detail="No valid student_id rows found in CSV")

    result = await trigger_campaign(campaign_id=resolved_campaign, student_ids=student_ids)
    if dial_immediately and result["queued_count"] > 0:
        background_tasks.add_task(outbound_worker.run_pending)
    return result


@app.get("/api/calls")
async def api_list_calls(
    direction: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """Return searchable, filterable call records."""
    rows = await list_calls(direction=direction or None, status=status or None, limit=limit)

    # In Free Trial TwiML mode, status_callback is restricted by Twilio, so sync
    # any open outbound calls that have a Twilio CallSid on dashboard refresh.
    if settings.TWILIO_TRIAL_TWIML_MODE and settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN:
        from twilio.rest import Client as TwilioClient
        import asyncio
        from datetime import datetime, timezone

        for r in rows:
            trace = r.get("error_trace") or ""
            if r.get("status") in ("ringing", "in-progress") and trace.startswith("Twilio CallSid: CA"):
                ca_sid = trace.split("Twilio CallSid:", 1)[1].strip()
                try:
                    def _fetch_status(sid: str = ca_sid) -> str:
                        tc = TwilioClient(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
                        return str(tc.calls(sid).fetch().status)

                    tw_status = await asyncio.to_thread(_fetch_status)
                    if tw_status in ("completed", "busy", "no-answer", "failed", "canceled"):
                        mapped = "no-answer" if tw_status in ("busy", "no-answer") else ("completed" if tw_status == "completed" else "failed")
                        outcome = "due_acknowledged" if mapped == "completed" else "dropped"
                        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        await update_call_status(r["call_id"], status=mapped, outcome=outcome, ended_at=now_iso)
                        r["status"] = mapped
                        r["outcome"] = outcome
                        r["ended_at"] = now_iso
                except Exception:
                    pass

    if q:
        needle = q.strip().lower()
        rows = [
            r
            for r in rows
            if needle in (r.get("call_id") or "").lower()
            or needle in (r.get("student_id") or "").lower()
            or needle in (r.get("caller_number") or "").lower()
            or needle in (r.get("outcome") or "").lower()
            or needle in (r.get("idempotency_key") or "").lower()
        ]
    for r in rows:
        if r.get("student_id"):
            r["masked_student_id"] = mask_student_id(r["student_id"])
    return {"calls": rows, "count": len(rows)}


@app.get("/api/calls/{call_id}")
async def api_get_call_detail(call_id: str) -> dict[str, Any]:
    """Return full call telemetry and ordered turn-by-turn transcript with latencies."""
    data = await get_call_with_turns(call_id)
    if not data:
        raise HTTPException(status_code=404, detail="Call not found")
    return data


@app.get("/api/callbacks")
async def api_list_callbacks(
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """Return human callback tickets."""
    rows = await list_callbacks(status=status or None, limit=limit)
    return {"callbacks": rows, "count": len(rows)}


@app.get("/api/students")
async def api_list_students(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
    """Return masked student directory for dashboard campaign selection."""
    async with get_db() as db:
        cur = await db.execute(
            "SELECT student_id, name, phone_number, hostel_block, room_number, "
            "pending_fee, mess_due, late_fee, due_date, preferred_language "
            "FROM students ORDER BY student_id ASC LIMIT ?;",
            (limit,),
        )
        rows = [dict(r) for r in await cur.fetchall()]
    for r in rows:
        r["masked_phone"] = mask_phone(r.pop("phone_number", ""))
    return {"students": rows, "count": len(rows)}


@app.post("/api/students/upload-csv")
async def api_upload_students_csv(file: UploadFile = File(...)) -> dict[str, Any]:
    """Import or update student fee records from a college/hostel CSV export."""
    import csv
    import io

    raw = (await file.read()).decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(raw))
    upserted = 0
    async with get_db() as db:
        for row in reader:
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            sid = norm.get("student_id")
            name = norm.get("name")
            phone = norm.get("phone_number")
            if not (sid and name and phone):
                continue
            dob_raw = norm.get("dob") or "2004-01-01"
            dob_h = hash_dob(dob_raw, settings.DOB_HASH_SALT)
            await db.execute(
                """
                INSERT INTO students (
                    student_id, name, phone_number, dob_hash, hostel_block,
                    room_number, pending_fee, mess_due, late_fee, due_date, preferred_language
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(student_id) DO UPDATE SET
                    name = excluded.name,
                    phone_number = excluded.phone_number,
                    hostel_block = excluded.hostel_block,
                    room_number = excluded.room_number,
                    pending_fee = excluded.pending_fee,
                    mess_due = excluded.mess_due,
                    late_fee = excluded.late_fee,
                    due_date = excluded.due_date,
                    preferred_language = excluded.preferred_language;
                """,
                (
                    sid,
                    name,
                    phone,
                    dob_h,
                    norm.get("hostel_block") or "Main Block",
                    norm.get("room_number") or "101",
                    float(norm.get("pending_fee") or 0),
                    float(norm.get("mess_due") or 0),
                    float(norm.get("late_fee") or 0),
                    norm.get("due_date") or "2026-12-31",
                    norm.get("preferred_language") or "en",
                ),
            )
            upserted += 1
        await db.commit()
    return {"upserted_count": upserted}


@app.get("/api/faqs")
async def api_list_faqs() -> dict[str, Any]:
    """Return all bilingual FAQs."""
    faqs = await get_all_faqs()
    return {"faqs": faqs, "count": len(faqs)}


@app.post("/api/faqs")
async def api_create_faq(body: FAQCreateRequest) -> dict[str, Any]:
    """Add a new bilingual FAQ entry from the admin dashboard."""
    async with get_db() as db:
        cur = await db.execute(
            """
            INSERT INTO faqs (category, question_en, answer_en, question_hi, answer_hi, keywords)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (
                body.category,
                body.question_en.strip(),
                body.answer_en.strip(),
                (body.question_hi or body.question_en).strip(),
                (body.answer_hi or body.answer_en).strip(),
                body.keywords.strip(),
            ),
        )
        await db.commit()
        return {"faq_id": cur.lastrowid, "status": "created"}


@app.post("/api/callbacks/{callback_id}/resolve")
async def api_resolve_callback(callback_id: int) -> dict[str, Any]:
    """Mark a human callback ticket as resolved."""
    async with get_db() as db:
        cur = await db.execute(
            "UPDATE callbacks SET status = 'resolved' WHERE callback_id = ?;",
            (callback_id,),
        )
        await db.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Callback not found")
    return {"callback_id": callback_id, "status": "resolved"}


@app.get("/api/settings/use-case")
async def api_get_use_case() -> dict[str, str]:
    """Return the active universal use-case profile."""
    return get_active_profile()


@app.post("/api/settings/use-case")
async def api_set_use_case(body: UseCaseRequest) -> dict[str, str]:
    """Switch active use-case profile ('hostel', 'bank', or 'custom') at runtime."""
    profile = set_active_use_case(body.use_case)
    if profile["use_case"] == "bank":
        async with get_db() as db:
            for faq in BANK_SAMPLE_FAQS:
                cur = await db.execute(
                    "SELECT 1 FROM faqs WHERE question_en = ? LIMIT 1;",
                    (faq["question_en"],),
                )
                if not await cur.fetchone():
                    await db.execute(
                        "INSERT INTO faqs (category, question_en, answer_en, question_hi, answer_hi, keywords) "
                        "VALUES (?, ?, ?, ?, ?, ?);",
                        (
                            faq["category"],
                            faq["question_en"],
                            faq["answer_en"],
                            faq["question_hi"],
                            faq["answer_hi"],
                            faq["keywords"],
                        ),
                    )
            await db.commit()
    return profile
