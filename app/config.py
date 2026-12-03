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
