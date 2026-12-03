# AI Bilingual Telephony Voice Agent — Master Implementation & Engineering Plan (`PLAN.md`)

## 1. Project Overview & Objective

Build a full-duplex, bilingual (**English & Hindi**) AI Voice Agent capable of handling real PSTN phone calls—both **Outbound** (automated reminders with live Q&A) and **Inbound** (caller verification, FAQ retrieval, and account-specific lookup)—engineered from first principles without all-in-one voice wrappers (such as Vapi, Retell, or Bland).

### Selected Use Case: **Hostel Fee & Administration Assistant**

* **Outbound Flow:** Triggers automated calls to students with pending hostel dues, delivers personalized fee amounts and due dates, and answers follow-up questions on payment methods, installments, or late fees in the same call.

* **Inbound Flow:** Answers incoming student/parent inquiries, verifies caller identity (Student ID + Date of Birth / registered PIN) before disclosing personal fee records, answers general hostel FAQs, declines out-of-scope queries, and logs human callback requests.

## 2. System Architecture & Tech Stack (100% Free Tier / Open-Source)

```text
┌─────────────┐   PSTN/SIP   ┌───────────────────────┐   WSS (8kHz μ-law)   ┌────────────────────────────┐
│  User Phone │ ◄──────────► │ Telephony Gateway     │ ◄──────────────────► │ FastAPI Media Orchestrator │
│ (EN / HI)   │              │ (Twilio / Exotel)     │                      │ (Async Python + WebSockets)│
└─────────────┘              └───────────────────────┘                      └──────┬───────┬──────┬──────┘
                                                                                   │       │      │
                                      ┌────────────────────────────────────────────┘       │      └─────────────────────────────┐
                                      ▼                                                    ▼                                    ▼
                        ┌──────────────────────────┐                         ┌──────────────────────────┐         ┌──────────────────────────┐
                        │ Speech-to-Text (STT)     │                         │ LLM Reasoning & Memory   │         │ Text-to-Speech (TTS)     │
                        │ Primary: Sarvam Saaras   │                         │ Primary: Gemini Flash    │         │ Primary: Sarvam Bulbul   │
                        │ Fallback: Deepgram Nova  │                         │ Fallback: Groq Llama 3   │         │ Fallback: Edge-TTS/Cache │
                        └──────────────────────────┘                         └────────────┬─────────────┘         └──────────────────────────┘
                                                                                          │
                                                                                          ▼
                                                                            ┌───────────────────────────┐
                                                                            │ Data & Observability      │
                                                                            │ SQLite (Demo) / Postgres  │
                                                                            │ (30+ Records, FAQ, Logs)  │
                                                                            └───────────────────────────┘
```

### Component Breakdown

* **Telephony Layer:** Twilio Programmable Voice (`<Connect><Stream>` bidirectional WebSockets delivering 8kHz mono `audio/x-mulaw` frames in 20ms chunks), exposed locally via `ngrok`.

* **Backend Orchestrator:** Python 3.11+ with **FastAPI**, `asyncio`, and `websockets`. Handles audio codec conversion (`audioop` μ-law ↔ 16kHz PCM), Voice Activity Detection (VAD), barge-in interruption clearing (`clear` WebSocket event), and turn-taking state.

* **Speech-to-Text (STT):** **Sarvam AI (Saaras)** for native Hindi/English/Hinglish code-mixed telephony audio, with **Deepgram Nova-2** as low-latency fallback.

* **AI Brain & Guardrails:** **Google Gemini API (Free Tier)** with session memory, structured tool-calling for database lookups, strict system prompt guardrails for out-of-scope deflection, and **Groq (`llama-3.3-70b-versatile`)** + deterministic FAQ matcher as fallbacks.

* **Text-to-Speech (TTS):** **Sarvam AI (Bulbul)** returning 8kHz μ-law audio chunks, with **Edge-TTS** + pre-recorded `.mulaw` audio clips as zero-latency fallbacks.

* **Database & Triggering:** **SQLite** (with WAL mode enabled for concurrent writes) pre-seeded with **30 mock student records** and a **15-item bilingual Hostel FAQ** table, plus a lightweight Web Dashboard / REST API / CSV uploader to trigger outbound campaigns and inspect logs.

## 3. Core Functional Requirements

### A. Outbound Engine

* **Multi-Modal Trigger:** Trigger calls via CSV upload (`POST /api/campaigns/upload-csv`), REST API (`POST /api/campaigns/trigger`), or Web UI button.

* **Idempotency & Deduplication:** Every campaign target generates a deterministic `idempotency_key` (`{campaign_id}:{student_id}`). Database `UNIQUE` constraints prevent duplicate dialing even if a trigger is fired repeatedly.

* **Concurrency & Smart Retries:** Managed via `asyncio.Semaphore(5)` for 5+ simultaneous active calls. Twilio StatusCallback webhooks (`busy`, `no-answer`, `failed`) automatically schedule exponential-backoff retries (up to `max_retries = 3`).

* **Interactive Two-Way Q&A:** Once the student answers and hears their personalized due summary, the agent stays on the line to answer questions in English or Hindi within the same call.

### B. Inbound Engine

* **Caller Identification & Verification:** Matches incoming `From` number against mock records, then requires **two-factor verbal verification** (Student ID + Date of Birth or registered PIN) before revealing sensitive fee balances or payment history.

* **Grounded Knowledge & Scope Control:** Answers strictly from SQLite student records and the FAQ knowledge base. Out-of-scope requests (e.g., academic grades, external news) are politely declined with an automated **human callback ticket** logged in the database.

### C. Conversational Quality (< 3s Latency)

* **Bilingual Code-Switching:** Dynamically responds in Hindi, English, or Hinglish matching the caller's spoken language.

* **Barge-In (Interruption) Handling:** Continuous inbound VAD detects user speech while TTS audio is streaming; immediately sends Twilio's `{"event": "clear"}` message, halts current TTS synthesis, and processes the new utterance.

* **Silence & Hang-Up Handling:** Prompts the user gently after 5 seconds of silence (*"Kya aap line par hain? / Are you still there?"*), closes cleanly after two consecutive timeouts, and finalizes transcripts on Twilio's `stop` WebSocket event.

## 4. Engineering Expectations Implementation

### 1. Full Traceability & Observability

Every call writes structured telemetry to SQLite/PostgreSQL and is searchable via `GET /api/calls` and a built-in Web Log Explorer:

* **`calls` Table:** `call_id` (CallSid), `idempotency_key`, `direction` (`inbound` | `outbound`), `caller_number` (masked), `student_id`, `verified` (boolean), `status` (`queued`, `locked`, `ringing`, `in-progress`, `completed`, `no-answer`, `failed`), `retry_count`, `next_retry_at`, `outcome` (`due_acknowledged`, `callback_requested`, `faq_resolved`, `dropped`), `created_at`, `answered_at`, `ended_at`, `error_trace`.

* **`call_turns` Table:** `turn_id`, `call_id`, `turn_index`, `speaker` (`user` | `ai` | `system`), `language_detected`, `transcript_text`, `vad_end_ts`, `stt_latency_ms`, `llm_ttft_ms` (Time-To-First-Token), `tts_latency_ms`, `total_turn_latency_ms`, `created_at`.

* **`callbacks` Table:** `callback_id`, `call_id`, `student_id`, `phone_number`, `reason`, `status` (`open`, `resolved`), `created_at`.

### 2. Parallel Outbound (5+ Live Calls & 10,000-Call Architecture)

* **Live Implementation (5+ Concurrent Calls):** Uses an async worker pool bounded by `asyncio.Semaphore(5)` with SQLite `BEGIN IMMEDIATE` atomic row-claiming (`status = 'locked'`) so workers never dial the same record concurrently.

* **Scale-Out Design for 10,000 Outbound Calls:**

  1. **Distributed Queue:** Replace in-process async loops with **Redis + Celery / BullMQ** partitioned across multiple stateless worker nodes.

  2. **Carrier CPS (Calls Per Second) Throttling:** Implement a Redis token-bucket rate limiter (e.g., 5–10 CPS) to comply with SIP trunk/Twilio CPS limits without dropping API requests, while sustaining ~500+ concurrent active calls (assuming 60s average call duration).

  3. **Database Upgrade:** Migrate from SQLite to **PostgreSQL** with **PgBouncer** connection pooling and composite B-tree indexes on `(status, next_retry_at)` and `idempotency_key`.

  4. **Campaign Windowing:** Enforce TRAI/DND calling hours (9:00 AM – 8:00 PM IST) directly in the queue scheduler.

### 3. Inbound Scale (Load-Test Script, Bottleneck Analysis & 1,000-Call Plan)

* **Load-Test Script (`tests/load_test.py`):** An `asyncio` + `websockets` simulator that spawns `N` concurrent virtual Twilio clients. Each client sends a `POST /voice/inbound` webhook, opens a WebSocket connection to `/media-stream`, streams pre-recorded 8kHz `.mulaw` speech chunks, and logs p50/p95/p99 end-to-end response latency and error rates.

* **Identified Bottlenecks:**

  1. **External Free-Tier Rate Limits (RPM/TPM):** Gemini free tier and Sarvam trial credits throttle requests per minute first under burst concurrency.

  2. **Single-Process Event Loop & GIL:** Real-time μ-law/PCM resampling and concurrent WebSocket frame serialization saturate a single CPU core around ~40–60 simultaneous streams.

  3. **SQLite Write Contention:** High-frequency per-turn transcript inserts cause write-lock queuing under heavy concurrency.

* **Scale-Out Plan for 1,000 Simultaneous Inbound Calls:**

  1. **Horizontal Auto-Scaling:** Deploy containerized FastAPI/WebSocket workers behind **AWS ALB / NGINX** with WebSocket stickiness, auto-scaling across 15–20 multi-core pods (~60 calls/pod).

  2. **Externalized Session State:** Store active conversation history and verification flags in **Redis** (with 30-minute TTL) instead of local process RAM.

  3. **Dedicated Inference & Media Offload:** Use enterprise provisioned throughput for STT/LLM/TTS (or self-host **Faster-Whisper** + **Piper/Kokoro TTS** on GPU nodes with dynamic batching) and offload audio transcoding to C-extensions/dedicated media workers.

### 4. Multi-Layer Reliability (Zero Dead Air Guarantee)

* **Strict Per-Stage Timeouts:** Every external network call is wrapped in `asyncio.wait_for()` (`STT: 2.0s`, `LLM TTFT: 1.8s`, `TTS: 2.0s`).

* **Conversational Filler Injection:** If LLM + TTS exceeds `1.1s`, a background task immediately streams a pre-cached, locally stored `.mulaw` filler phrase (*"Ek second, main check kar raha hoon..."* / *"One moment while I verify that..."*) so the user never experiences dead silence.

* **Automatic Provider Failover:**

  * `STT`: Sarvam Saaras → Deepgram Nova-2 → Prompt user to repeat.

  * `LLM`: Gemini Flash → Groq Llama 3 → Deterministic keyword-based FAQ fallback engine.

  * `TTS`: Sarvam Bulbul → Edge-TTS → Pre-recorded `.mulaw` apology + automatic callback ticket creation.

## 5. Additional Scalability & Security Hardening

### Advanced Scalability Enhancements

* **Sentence-Level Streaming Pipeline:** Buffer LLM output tokens until the first punctuation boundary (`.`, `?`, `।`), immediately dispatch that sentence to TTS, and stream audio back while the LLM generates the next sentence—cutting perceived latency by 40–50%.

* **Pre-Cached Greeting & Filler Audio Bank:** Pre-encode static prompts (greetings, verification requests, fillers, fallbacks) into raw 8kHz `.mulaw` byte arrays on disk/memory at server startup to eliminate TTS API calls for repetitive turns.

* **Backpressure & Frame Drop Guard:** Monitor outbound WebSocket queue depth per call; if network jitter causes frame buildup beyond 300ms, drop stale frames rather than letting audio latency snowball.

### Production Security & Privacy Controls

* **Webhook Signature Verification:** Validate the `X-Twilio-Signature` HMAC-SHA1 header on every incoming HTTP webhook and WebSocket handshake to block spoofed requests and unauthorized toll-fraud calls.

* **Prompt Injection & Jailbreak Defense:** Isolate user transcripts inside strict XML tags (`<user_speech>...</user_speech>`) with system-level instructions forbidding instruction overrides, SQL/tool parameter manipulation, or cross-student data queries.

* **PII Redaction & Masking in Logs:** Automatically mask sensitive identifiers (dates of birth, full phone numbers, student IDs) in plain-text logs and UI views (e.g., `STU-****42`, `+91******3210`), comparing verification secrets using salted SHA-256 hashes.

* **Strict Tool-Call Scoping:** Bind the authenticated `student_id` to the server-side WebSocket session state once verified—never allow the LLM to pass an arbitrary `student_id` extracted from user speech into database lookup tools.

* **Secrets & Rate Limiting:** Enforce `.env` secret management (`.env.example` committed, `.env` and `*.db` gitignored), TLS (`wss://` and `https://`) in transit, and per-IP / per-caller rate limiting to prevent telephony denial-of-service (TDoS) flooding.

## 6. Repository Structure & Deliverables

```text
voice-agent/
├── app/
│   ├── __init__.py
│   ├── main.py                 # FastAPI app, Twilio webhooks & WebSocket media handler
│   ├── config.py               # Pydantic settings, timeouts, fallback thresholds
│   ├── telephony/
│   │   ├── __init__.py
│   │   ├── twilio_handler.py   # Bidirectional μ-law stream loop & barge-in clear logic
│   │   └── outbound_worker.py  # Semaphore-bounded parallel dialer & retry scheduler
│   ├── pipeline/
│   │   ├── __init__.py
│   │   ├── stt.py              # Sarvam AI + Deepgram fallback wrapper
│   │   ├── llm.py              # Gemini + Groq + keyword FAQ fallback + XML guardrails
│   │   ├── tts.py              # Sarvam AI + Edge-TTS + cached .mulaw fillers
│   │   └── vad.py              # Energy/WebRTC Voice Activity Detection
│   ├── db/
│   │   ├── __init__.py
│   │   ├── database.py         # SQLite WAL connection & atomic row-locking
│   │   ├── models.py           # Students, FAQs, Calls, CallTurns, Callbacks schemas
│   │   └── seed_data.py        # 30 mock student records + 15 bilingual FAQs
│   └── static/
│       └── dashboard.html      # Outbound trigger UI + Searchable Call Traceability UI
├── scripts/
│   └── generate_cached_audio.py # Pre-generates 8kHz .mulaw fillers & fallback clips
├── tests/
│   ├── __init__.py
│   ├── test_pipeline.py        # Offline bilingual STT -> LLM -> TTS latency benchmark
│   ├── test_idempotency.py     # Deduplication, auth scoping & prompt injection tests
│   └── load_test.py            # Concurrent WebSocket inbound load simulator
├── assets/
│   └── cached_audio/           # Pre-encoded 8kHz .mulaw fillers & fallback clips
├── .env.example                # Safe template for API keys (no real secrets)
├── .gitignore                  # Ignores .env, *.db, __pycache__, .venv
├── requirements.txt
├── README.md                   # Setup guide, bottleneck metrics & scaling diagrams
└── PLAN.md                     # Complete architecture & engineering plan
```

## 7. Phased Implementation Prompts (For AI Coding Assistant)

### Phase 1: Project Skeleton & Environment Setup

> Read `PLAN.md` thoroughly. Create the exact directory structure defined in Section 6, along with `requirements.txt`, `.gitignore` (ignoring `.env`, `*.db`, `__pycache__`, and `.venv`), and `.env.example` containing placeholder variables for Twilio, Sarvam AI, Google Gemini, Groq, `PUBLIC_BASE_URL`, and `SKIP_TWILIO_SIGNATURE`. Do not write the application source code yet—only create the folders, empty `__init__.py` files, and configuration templates.

### Phase 2: Database Layer & Mock Data Seeding

> Implement Phase 2 from `PLAN.md`:
>
> 1. Build `app/config.py` using Pydantic `BaseSettings` to load environment variables, timeouts (`STT: 2.0s`, `LLM TTFT: 1.8s`, `TTS: 2.0s`, `FILLER_DELAY: 1.1s`), and retry limits.
>
> 2. Build `app/db/models.py` and `app/db/database.py` using SQLite with WAL mode enabled (`PRAGMA journal_mode=WAL;`) and atomic row-locking helpers. Include tables for `students`, `faqs`, `calls`, `call_turns`, and `callbacks`, strictly matching the telemetry and idempotency columns in Section 4.
>
> 3. Build `app/db/seed_data.py` with 30 realistic Indian student records (varied hostel blocks, pending fee amounts, due dates, salted SHA-256 DOB hashes, and phone numbers) and 15 comprehensive bilingual (English & Hindi) hostel FAQs covering payment methods, late fee penalties, mess dues, and hostel timings. Ensure running `python -m app.db.seed_data` initializes and seeds `hostel_agent.db` idempotently.

### Phase 3: Bilingual AI & Voice Pipeline with Fallbacks

> Implement `app/pipeline/` following `PLAN.md`:
>
> 1. `vad.py`: Lightweight energy-based / WebRTC Voice Activity Detection for 8kHz 16-bit PCM frames to detect end-of-speech and user barge-in interruptions.
>
> 2. `stt.py`: Speech-to-Text wrapper using Sarvam AI (`saaras`) as primary for Hindi/English/Hinglish audio, with Deepgram as fallback, wrapped in `asyncio.wait_for`.
>
> 3. `llm.py`: Google Gemini Flash conversational engine with Groq (`llama-3.3-70b-versatile`) fallback and a deterministic keyword-FAQ fallback if both APIs fail. Enforce strict XML prompt-injection boundaries (`<user_speech>`), bilingual code-switching matching the caller's language, out-of-scope deflection, and server-side session binding so the LLM can only query records for the verified `student_id`.
>
> 4. `tts.py`: Text-to-Speech wrapper using Sarvam AI (`bulbul`) returning 8kHz μ-law audio, with `edge-tts` (converted to 8kHz μ-law via `audioop`/pydub) as fallback.
>
> 5. Create `scripts/generate_cached_audio.py` to pre-generate raw 8kHz `.mulaw` audio clips in `assets/cached_audio/` for greetings, bilingual fillers (*"Ek second, main check kar raha hoon..."*), silence prompts, and error fallbacks.
>
> 6. Create `tests/test_pipeline.py` to test an end-to-end Hindi and English query offline and print `stt_latency_ms`, `llm_ttft_ms`, and `tts_latency_ms`.

### Phase 4: Twilio Inbound WebSockets & Barge-In Handling

> Implement `app/telephony/twilio_handler.py` and the inbound endpoints in `app/main.py` per `PLAN.md`:
>
> 1. Add FastAPI middleware/dependency to verify `X-Twilio-Signature` HMAC-SHA1 headers on all Twilio HTTP webhooks (with a `SKIP_TWILIO_SIGNATURE=true` flag in `.env` for local load testing).
>
> 2. Implement `POST /voice/inbound` returning TwiML `<Connect><Stream url="wss://{PUBLIC_BASE_URL}/media-stream" /></Connect>` and creating an initial `calls` record in SQLite.
>
> 3. Implement the bidirectional WebSocket handler `/media-stream` handling `start`, `media` (base64 8kHz μ-law), and `stop` events:
>
>    * Play pre-cached welcome greeting immediately on `start`.
>
>    * Implement barge-in: if VAD detects user speech while TTS frames are streaming, immediately send `{"event": "clear", "streamSid": ...}` to Twilio, cancel the active TTS task, and process the interruption.
>
>    * Launch a background filler timer (`1.1s`) during LLM/TTS generation so dead air never occurs.
>
>    * Handle 5-second silence prompts and clean call termination after two consecutive timeouts.
>
>    * Mask PII (DOBs, full IDs) in logs and save every turn's transcript and millisecond stage latencies to `call_turns`.

### Phase 5: Parallel Outbound Engine & Traceability Dashboard

> Implement Phase 5 from `PLAN.md`:
>
> 1. Build `app/telephony/outbound_worker.py`:
>
>    * Accept batch triggers (list of student IDs or CSV upload) and generate deterministic `idempotency_key` (`{campaign_id}:{student_id}`) to guarantee zero duplicate calls.
>
>    * Use `asyncio.Semaphore(5)` and atomic SQLite row-claiming (`status = 'locked'`) to dial 5+ calls concurrently via Twilio REST API.
>
>    * Implement `POST /voice/outbound` (delivers personalized fee due message and transitions seamlessly into the interactive WebSocket Q&A loop) and `POST /voice/status` (Twilio StatusCallback webhook that records `answered_at`, `ended_at`, final outcome, and schedules exponential-backoff retries up to 3 times on `busy`, `no-answer`, or `failed`).
>
> 2. Build `app/static/dashboard.html` and supporting REST endpoints (`/api/calls`, `/api/calls/{call_id}`, `/api/campaigns/trigger`, `/api/campaigns/upload-csv`, `/api/callbacks`):
>
>    * Provide a clean UI to trigger outbound campaigns via button or CSV upload.
>
>    * Provide a searchable, filterable Call Traceability table showing Call ID, direction, masked phone/student ID, status, retry count, outcome, error traces, and an expandable turn-by-turn transcript with `stt_latency_ms`, `llm_ttft_ms`, and `tts_latency_ms` timestamps.

### Phase 6: Load Testing, Security Unit Tests & Final `README.md`

> Implement Phase 6 from `PLAN.md`:
>
> 1. Build `tests/test_idempotency.py` verifying that duplicate outbound triggers are rejected by `idempotency_key`, unverified inbound callers cannot access student fee balances, and prompt injection attempts cannot leak other students' records.
>
> 2. Build `tests/load_test.py` using `asyncio` and `websockets` to simulate `N` concurrent inbound callers (configurable via CLI `--concurrency 10 25 50`) hitting `/voice/inbound` and streaming pre-recorded 8kHz `.mulaw` audio over `/media-stream`, reporting p50, p95, and p99 turn latency, error rates, and throughput.
>
> 3. Write a comprehensive `README.md` covering setup instructions, architecture diagrams, security controls, a dedicated section for Load Test Results & Bottleneck Analysis (with placeholders clearly marked for pasting terminal benchmark output), and detailed engineering designs for scaling to 10,000 outbound calls and 1,000 concurrent inbound calls.