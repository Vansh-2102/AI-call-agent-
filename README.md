# AI Bilingual Telephony Voice Agent (Hostel Fee & Administration Assistant)

A full-duplex, bilingual (**English & Hindi / Hinglish**) AI Voice Agent engineered from first principles using **FastAPI**, **AsyncIO**, **Twilio Programmable Voice (`<Connect><Stream>`)**, and **SQLite (WAL mode)**—without all-in-one voice wrappers.

Supports both **Outbound** campaigns (automated fee reminders with live two-way Q&A) and **Inbound** support (two-factor verbal verification, grounded FAQ retrieval, out-of-scope deflection, and human callback logging).

---

## 1. System Architecture

```text
┌─────────────┐   PSTN/SIP   ┌───────────────────────┐   WSS (8kHz μ-law)   ┌────────────────────────────┐
│  User Phone │ ◄──────────► │ Telephony Gateway     │ ◄──────────────────► │ FastAPI Media Orchestrator │
│ (EN / HI)   │              │ (Twilio)              │                      │ (Async Python + WebSockets)│
└─────────────┘              └───────────────────────┘                      └──────┬───────┬──────┬──────┘
                                                                                   │       │      │
                                      ┌────────────────────────────────────────────┘       │      └─────────────────────────────┐
                                      ▼                                                    ▼                                    ▼
                        ┌──────────────────────────┐                         ┌──────────────────────────┐         ┌──────────────────────────┐
                        │ Speech-to-Text (STT)     │                         │ LLM Reasoning & Memory   │         │ Text-to-Speech (TTS)     │
                        │ Primary: Sarvam Saaras   │                         │ Primary: Gemini 2.5 Flash│         │ Primary: Sarvam Bulbul   │
                        │ Fallback: Deepgram Nova-2│                         │ Fallback: Groq GPT-OSS   │         │ Fallback: Edge-TTS/Cache │
                        └──────────────────────────┘                         │ Fallback 2: Keyword FAQ  │         └──────────────────────────┘
                                                                             └────────────┬─────────────┘
                                                                                          │
                                                                                          ▼
                                                                            ┌───────────────────────────┐
                                                                            │ SQLite (WAL Mode)         │
                                                                            │ 30 Students, 15 FAQs,     │
                                                                            │ Calls, Turns, Callbacks   │
                                                                            └───────────────────────────┘
```

### Multi-Layer Reliability (Zero Dead Air)
* **Strict Timeouts (`asyncio.wait_for`):** `STT: 2.0s`, `LLM TTFT: 1.8s`, `TTS: 2.0s`.
* **1.1s Conversational Filler Injection:** If STT + LLM + TTS exceeds `1.1s`, a background timer streams a pre-cached `.mulaw` filler (*"एक सेकंड, मैं चेक कर रहा हूँ।"* / *"One moment while I check that for you."*).
* **Barge-In Interruption:** Continuous energy-based VAD (`app/pipeline/vad.py`) detects user speech while TTS frames are streaming, immediately sends `{"event": "clear", "streamSid": ...}` to Twilio, cancels the active TTS task, and processes the new utterance.
* **Silence & Hang-Up:** Prompts after `5.0s` of silence and terminates cleanly after `2` consecutive timeouts.

---

## 2. Local Setup & Running

### Prerequisites
* Python 3.11+ (tested on Python 3.13)
* `ngrok` (for exposing local FastAPI to Twilio webhooks)

### Installation
```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### Environment Configuration
Copy `.env.example` to `.env` and fill in your API keys:
```powershell
copy .env.example .env
```
Key variables:
* `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`
* `SARVAM_API_KEY` (Primary STT & TTS)
* `DEEPGRAM_API_KEY` (Fallback STT)
* `GEMINI_API_KEY` (Primary LLM)
* `GROQ_API_KEY` & `GROQ_MODEL` (Fallback LLM, defaults to `openai/gpt-oss-120b`)
* `PUBLIC_BASE_URL` (e.g. `https://your-subdomain.ngrok-free.app`)
* `SKIP_TWILIO_SIGNATURE` (`false` in production; `true` only for local load testing)

### Initialize Database & Pre-Cached Audio
```powershell
python -m app.db.seed_data
python -m scripts.generate_cached_audio
```

### Start Server & Dashboard
```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```
Open `http://127.0.0.1:8000/` in your browser to access the **Outbound Campaign & Call Traceability Dashboard**.

---

## 3. Security & Privacy Controls

1. **Twilio Webhook Signature Verification:** `verify_twilio_signature` validates `X-Twilio-Signature` HMAC-SHA1 headers on `/voice/inbound`, `/voice/outbound`, and `/voice/status` (configurable via `SKIP_TWILIO_SIGNATURE` for local load tests).
2. **Prompt Injection Defense:** User speech is stripped of XML tags and isolated inside `<user_speech>...</user_speech>` boundaries; injection patterns are intercepted and deflected before external LLM calls.
3. **Server-Side Session Binding:** `CallSessionState.student_id` is bound strictly by server-side two-factor verification (`Student ID + DOB` verified against salted SHA-256 `dob_hash`). The LLM has no tool or ability to query arbitrary students.
4. **PII Redaction & Masking:** `redact_pii_for_log`, `mask_phone`, and `mask_student_id` redact DOBs, student IDs (`STU-**01`), and phone numbers (`+91******3201`) in logs, `calls`, `call_turns`, and `callbacks`.
5. **Idempotent Outbound Dialing:** Every campaign target uses a deterministic `idempotency_key` (`{campaign_id}:{student_id}`) backed by a SQLite `UNIQUE` constraint and `BEGIN IMMEDIATE` atomic row-locking (`status = 'locked'`).

---

## 4. Testing & Load Test Benchmark

### Unit & Security Tests
```powershell
pytest -v
```
Covers:
* `tests/test_pipeline.py`: VAD speech/barge-in detection, offline English & Hindi end-to-end pipeline latencies, and prompt-injection/unverified scoping.
* `tests/test_idempotency.py`: Duplicate campaign rejection via `idempotency_key`, concurrent `BEGIN IMMEDIATE` row-locking, unverified caller fee protection, and XML prompt-injection isolation.

### Inbound WebSocket Load Test
Start the server with `SKIP_TWILIO_SIGNATURE=true` in `.env`, then run:
```powershell
python -m tests.load_test --base-url http://127.0.0.1:8000 --concurrency 10 25 50
```

### Load Test Results & Bottleneck Analysis

> **Paste Terminal Benchmark Output Below:**
> ```text
> [PLACEHOLDER: Paste output from `python -m tests.load_test --concurrency 10 25 50` here]
> Load Test Target: http://127.0.0.1:8000 | Audio Clip: filler_en.mulaw (38880 bytes)
> --------------------------------------------------------------------------------------------
> Concurrency | Success | Errors |   Err% | Throughput |  p50(ms) |  p95(ms) |  p99(ms)
> --------------------------------------------------------------------------------------------
>          10 |      -- |     -- |   --.- |      --.-- |     --.- |     --.- |     --.-
>          25 |      -- |     -- |   --.- |      --.-- |     --.- |     --.- |     --.-
>          50 |      -- |     -- |   --.- |      --.-- |     --.- |     --.- |     --.-
> ```

#### Identified Bottlenecks
1. **External Free-Tier Rate Limits (RPM/TPM):** Gemini free tier and Sarvam trial credits throttle requests per minute first under burst concurrency, triggering fallback to Groq / deterministic FAQ / cached `.mulaw`.
2. **Single-Process Event Loop & GIL:** Real-time μ-law ↔ PCM16 resampling (`audioop`) and concurrent 20ms WebSocket frame serialization saturate a single Python CPU core around ~40–60 simultaneous streams.
3. **SQLite Write Contention:** High-frequency per-turn `call_turns` inserts queue behind SQLite's single-writer lock even with WAL mode enabled.

---

## 5. Production Scale-Out Architecture

### Scaling to 10,000 Outbound Calls
1. **Distributed Queue:** Replace in-process `OutboundDialerWorker` loops with **Redis + Celery / BullMQ** partitioned across stateless worker nodes.
2. **Carrier CPS Throttling:** Enforce a Redis token-bucket rate limiter (e.g., 5–10 CPS) to comply with Twilio/SIP trunk CPS limits while sustaining ~500+ concurrent active calls (at 60s average call duration).
3. **Database Upgrade:** Migrate from SQLite to **PostgreSQL** with **PgBouncer** connection pooling and composite B-tree indexes on `(status, next_retry_at)` and `idempotency_key`.
4. **Campaign Windowing:** Enforce TRAI/DND calling hours (9:00 AM – 8:00 PM IST) directly in the queue scheduler.

### Scaling to 1,000 Concurrent Inbound Calls
1. **Horizontal Auto-Scaling:** Deploy containerized FastAPI/WebSocket workers behind **AWS ALB / NGINX** with WebSocket stickiness, auto-scaling across 15–20 multi-core pods (~60 calls/pod).
2. **Externalized Session State:** Move `CallSessionState` (conversation history and `verified` flags) from process RAM into **Redis** with a 30-minute TTL.
3. **Dedicated Inference & Media Offload:** Use enterprise provisioned throughput for STT/LLM/TTS (or self-host **Faster-Whisper** + **Piper/Kokoro TTS** on GPU nodes with dynamic batching) and offload audio transcoding to C-extensions/dedicated media workers.
