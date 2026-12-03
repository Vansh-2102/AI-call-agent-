# Project Progress & Status (`status.md`)

**Project:** AI Bilingual Telephony Voice Agent (Hostel Fee & Administration Assistant)  
**Plan Reference:** `plain.md`  
**Last Updated:** 2026-12-03

---

## Overall Phase Status

| Phase | Description | Status | Notes |
| :--- | :--- | :--- | :--- |
| **Phase 1** | Project Skeleton & Environment Setup | **Completed** | Directory structure, `__init__.py` files, `requirements.txt`, `.gitignore`, `.env.example`, and `status.md` created. |
| **Phase 2** | Database Layer & Mock Data Seeding | **Completed** | `app/config.py`, `app/db/models.py`, `app/db/database.py`, `app/db/seed_data.py` implemented and verified against `hostel_agent.db` (WAL mode, 30 students, 15 bilingual FAQs). |
| **Phase 3** | Bilingual AI & Voice Pipeline with Fallbacks | **Completed** | `app/pipeline/{vad,stt,llm,tts}.py`, `scripts/generate_cached_audio.py`, `assets/cached_audio/*.mulaw`, and `tests/test_pipeline.py` implemented and verified (`3 passed`). |
| **Phase 4** | Twilio Inbound WebSockets & Barge-In Handling | **Completed** | `app/telephony/twilio_handler.py` and `app/main.py` implemented and verified (403 signature check, 200 TwiML `/voice/inbound`, bidirectional `/media-stream` greeting & stop). |
| **Phase 5** | Parallel Outbound Engine & Traceability Dashboard | **Completed** | `app/telephony/outbound_worker.py`, `app/static/dashboard.html`, and outbound/API routes in `app/main.py` implemented and verified. |
| **Phase 6** | Load Testing, Security Unit Tests & Final `README.md` | **Completed** | `tests/test_idempotency.py`, `tests/load_test.py`, and `README.md` implemented and verified (`7 passed`). |

---

## Phase 1 Details (Completed)

### Created Directories
- `app/`
- `app/telephony/`
- `app/pipeline/`
- `app/db/`
- `app/static/`
- `scripts/`
- `tests/`
- `assets/cached_audio/`

### Created Files
- `app/__init__.py` (empty package initializer)
- `app/telephony/__init__.py` (empty package initializer)
- `app/pipeline/__init__.py` (empty package initializer)
- `app/db/__init__.py` (empty package initializer)
- `tests/__init__.py` (empty package initializer)
- `requirements.txt` — Python dependencies for FastAPI, Twilio, Sarvam AI/Deepgram/Gemini/Groq/Edge-TTS, audio processing, SQLite (`aiosqlite`), and `pytest`.
- `.gitignore` — Excludes `.env`, `*.db`, `*.db-wal`, `*.db-shm`, `__pycache__/`, `.venv/`, and cache/OS artifacts.
- `.env.example` — Placeholder environment variables for Twilio, Sarvam AI, Deepgram, Google Gemini, Groq, `PUBLIC_BASE_URL`, `SKIP_TWILIO_SIGNATURE`, and `DATABASE_PATH`.
- `status.md` — This project progress tracker.

---

## Phase 2 Details (Completed)

- **`app/config.py`:** Implemented `Settings` (Pydantic `BaseSettings`) loading `.env` variables, per-stage latency timeouts (`STT_TIMEOUT_SEC=2.0`, `LLM_TTFT_TIMEOUT_SEC=1.8`, `TTS_TIMEOUT_SEC=2.0`, `FILLER_DELAY_SEC=1.1`), concurrency/retry limits (`OUTBOUND_CONCURRENCY=5`, `MAX_RETRIES=3`), silence/backpressure thresholds, and `DOB_HASH_SALT`.
- **`app/db/models.py`:** Defined SQLite DDL (`students`, `faqs`, `calls`, `call_turns`, `callbacks` with indexes on `(status, next_retry_at)`, `idempotency_key`, etc.), Pydantic models, and PII helpers (`hash_dob`, `mask_phone`, `mask_student_id`).
- **`app/db/database.py`:** Implemented async SQLite layer (`aiosqlite`) with `PRAGMA journal_mode=WAL;`, `BEGIN IMMEDIATE` atomic row-locking (`claim_next_outbound_call`, `claim_specific_call`), idempotent outbound enqueueing (`enqueue_outbound_call`), student/FAQ lookups, DOB verification, and call/turn/callback telemetry helpers.
- **`app/db/seed_data.py`:** Added 30 Indian student records (varied hostel blocks, fees, due dates, salted SHA-256 DOB hashes, `+91` phone numbers) and 15 bilingual (English & Hindi) hostel FAQs. Verified `python -m app.db.seed_data` runs idempotently (`30 students, 15 bilingual FAQs`) and confirmed `journal_mode: wal`.

---

## Phase 3 Details (Completed)

- **`app/pipeline/vad.py`:** Energy-based VAD (`VoiceActivityDetector`) for 8kHz 16-bit PCM & μ-law frames, supporting adaptive noise floor, barge-in speech onset (`SPEECH_START`), and end-of-speech (`SPEECH_END`).
- **`app/pipeline/stt.py`:** `STTService` wrapping Sarvam AI (`saaras:v2`) primary and Deepgram (`nova-2`) fallback in `asyncio.wait_for` (`STT_TIMEOUT_SEC=2.0`), with 8kHz→16kHz WAV encoding.
- **`app/pipeline/llm.py`:** `LLMService` with Gemini (`gemini-2.5-flash`) → Groq (`llama-3.3-70b-versatile`) → deterministic keyword FAQ & verified student lookup fallback, `<user_speech>` XML prompt-injection boundaries, bilingual English/Hindi/Hinglish code-switching, out-of-scope deflection, and server-bound `CallSessionState`.
- **`app/pipeline/tts.py`:** `TTSService` wrapping Sarvam AI (`bulbul:v2`) → `edge-tts` (decoded via PyAV/pydub to 8kHz μ-law) → pre-cached `.mulaw` fallback.
- **`scripts/generate_cached_audio.py`:** Generated 7 pre-cached 8kHz `.mulaw` clips in `assets/cached_audio/` (`greeting_bilingual`, `filler_hi`, `filler_en`, `silence_prompt`, `apology_hi`, `apology_en`, `goodbye_bilingual`).
- **`tests/test_pipeline.py`:** Verified VAD, offline English/Hindi end-to-end pipeline with stage latencies, and prompt-injection/unverified scoping (`3 passed`).

---

## Phase 4 Details (Completed)

- **`app/telephony/twilio_handler.py`:** Implemented `verify_twilio_signature` (`X-Twilio-Signature` HMAC-SHA1 dependency with `SKIP_TWILIO_SIGNATURE` toggle), `redact_pii_for_log` (masks DOBs, student IDs, and phone numbers), two-factor verbal verification (`Student ID + DOB`), and `TwilioMediaSession` for `/media-stream` (`start` greeting, `media` VAD + barge-in `clear` event, 1.1s background filler timer, 5s silence prompts with 2-timeout hangup, 300ms backpressure guard, and `call_turns` latency persistence).
- **`app/main.py`:** Implemented FastAPI app with `lifespan` DB init, `GET /health`, `POST /voice/inbound` (TwiML `<Connect><Stream>` + SQLite `calls` creation), and `@app.websocket("/media-stream")`.

---

## Phase 5 Details (Completed)

- **`app/telephony/outbound_worker.py`:** Implemented deterministic `idempotency_key` (`{campaign_id}:{student_id}`) campaign enqueueing (`trigger_campaign`), CSV parser (`parse_campaign_csv`), `OutboundDialerWorker` bounded by `asyncio.Semaphore(5)` with SQLite `BEGIN IMMEDIATE` atomic row-claiming, and `handle_status_callback` scheduling exponential-backoff retries up to `MAX_RETRIES=3` on `busy`/`no-answer`/`failed`.
- **`app/main.py`:** Added `POST /voice/outbound`, `POST /voice/status`, `GET /` (dashboard), `POST /api/campaigns/trigger`, `POST /api/campaigns/upload-csv`, `GET /api/calls`, `GET /api/calls/{call_id}`, `GET /api/callbacks`, and `GET /api/students`.
- **`app/static/dashboard.html`:** Built dark-themed Web Dashboard with outbound campaign trigger, CSV upload, searchable/filterable Call Traceability table, expandable turn-by-turn transcript & stage latency viewer (`stt_latency_ms`, `llm_ttft_ms`, `tts_latency_ms`), and Human Callback Tickets table.

---

## Phase 6 Details (Completed)

- **`tests/test_idempotency.py`:** Verified deterministic `idempotency_key` duplicate rejection, concurrent `BEGIN IMMEDIATE` atomic row-claiming, unverified inbound caller fee protection, and XML prompt-injection isolation (`4 passed`).
- **`tests/load_test.py`:** Built CLI load simulator (`--base-url`, `--concurrency 10 25 50`, `--audio-file`) driving `/voice/inbound` + `/media-stream` WebSockets and reporting p50/p95/p99 latency, error rate, and throughput.
- **`README.md`:** Documented architecture diagrams, setup instructions, security controls, Load Test Results & Bottleneck Analysis placeholders, and scale-out designs for 10,000 outbound and 1,000 concurrent inbound calls.

---

## All Phases Completed
All 6 phases from `plain.md` are implemented and verified (`pytest -v`: 7 passed).
