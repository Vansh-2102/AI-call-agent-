"""Application configuration loaded from environment variables via Pydantic BaseSettings."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized settings for telephony, AI pipeline, timeouts, retries, and database."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Telephony (Twilio) ---
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = ""
    TWILIO_PHONE_NUMBER: str = ""

    # --- AI Providers ---
    SARVAM_API_KEY: str = ""
    DEEPGRAM_API_KEY: str = ""
    GEMINI_API_KEY: str = ""
    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-120b"

    # --- Server & Webhook Security ---
    PUBLIC_BASE_URL: str = "http://localhost:8000"
    SKIP_TWILIO_SIGNATURE: bool = False
    TWILIO_TRIAL_TWIML_MODE: bool = False

    # --- Database ---
    DATABASE_PATH: str = "hostel_agent.db"

    # --- Universal Use-Case Mode ('hostel' | 'bank' | 'custom') ---
    USE_CASE: str = "hostel"

    # --- Per-Stage Latency Timeouts (seconds) ---
    STT_TIMEOUT_SEC: float = 2.0
    LLM_TTFT_TIMEOUT_SEC: float = 1.8
    TTS_TIMEOUT_SEC: float = 2.0
    FILLER_DELAY_SEC: float = 1.1

    # --- Concurrency, Retries & Call Flow ---
    OUTBOUND_CONCURRENCY: int = 5
    MAX_RETRIES: int = 3
    RETRY_BASE_DELAY_SEC: int = 30
    SILENCE_PROMPT_SEC: float = 5.0
    MAX_SILENCE_PROMPTS: int = 2
    BACKPRESSURE_MAX_MS: int = 300

    # --- Security / PII Hashing ---
    DOB_HASH_SALT: str = "hostel-voice-agent-salt-v1"


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()


settings = get_settings()


USE_CASE_PROFILES: dict[str, dict[str, str]] = {
    "hostel": {
        "title": "Hostel Fee & Administration Assistant",
        "scope": "hostel fees, mess dues, late fee penalties, payment methods, and hostel timings",
        "greeting_en": (
            "Namaste! Welcome to the Hostel Fee and Administration Helpline. "
            "Please tell me how I can help you today, in English or Hindi."
        ),
    },
    "bank": {
        "title": "Bank Customer Care Assistant (Non-Critical)",
        "scope": "expiring cards, pending KYC documents, branch timings, card blocking steps, and service request status",
        "greeting_en": (
            "Namaste! Welcome to Bank Customer Care. "
            "I can help with branch timings, card blocking, request status, or document reminders in English or Hindi."
        ),
    },
    "custom": {
        "title": "Universal AI Voice Assistant",
        "scope": "the organization's records, reminders, and Knowledge Base FAQs",
        "greeting_en": (
            "Namaste! Welcome to our AI Voice Support Assistant. "
            "Please tell me how I can help you today, in English or Hindi."
        ),
    },
}

_ACTIVE_USE_CASE: str = settings.USE_CASE if settings.USE_CASE in USE_CASE_PROFILES else "hostel"


def get_active_use_case() -> str:
    """Return active use-case key ('hostel', 'bank', or 'custom')."""
    return _ACTIVE_USE_CASE


def set_active_use_case(use_case: str) -> dict[str, str]:
    """Switch active use-case profile at runtime."""
    global _ACTIVE_USE_CASE
    key = use_case.strip().lower()
    if key not in USE_CASE_PROFILES:
        key = "custom"
    _ACTIVE_USE_CASE = key
    return {"use_case": key, **USE_CASE_PROFILES[key]}


def get_active_profile() -> dict[str, str]:
    """Return metadata for the currently active use-case profile."""
    return {"use_case": _ACTIVE_USE_CASE, **USE_CASE_PROFILES[_ACTIVE_USE_CASE]}
