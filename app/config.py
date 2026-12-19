"""The only place environment variables are read (see CLAUDE.md)."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ENV: Literal["local", "test", "prod"] = "local"
    LOG_LEVEL: Literal["debug", "info", "warning", "error"] = "info"

    # LLM providers
    GEMINI_API_KEY: SecretStr
    GROQ_API_KEY: SecretStr
    GEMINI_MODEL: str = (
        "gemini-3.5-flash-lite"  # 3.8-flash: stronger, but often overloaded on the free tier
    )
    GEMINI_FAST_MODEL: str = "gemini-3.5-flash-lite"
    GROQ_MODEL: str = "openai/gpt-oss-120b"
    GROQ_FAST_MODEL: str = "openai/gpt-oss-20b"
    GEMINI_EMBEDDING_MODEL: str = "gemini-embedding-001"
    LLM_TIMEOUT_S: float = 30.0
    # Requests per minute per provider, per process (free-tier friendly defaults)
    GEMINI_RPM: int = 10
    GROQ_RPM: int = 30
    # Active prompt version per agent; missing agents use v1. Env: PROMPT_VERSIONS='{"triage": 2}'
    PROMPT_VERSIONS: dict[str, int] = {}

    # Infrastructure
    DATABASE_URL: str = "postgresql://careflow:careflow@localhost:5433/careflow"
    REDIS_URL: str = "redis://localhost:6379/0"
    CHROMA_HOST: str = "localhost"
    CHROMA_PORT: int = 8001

    # API auth
    PATIENT_API_KEY: SecretStr = SecretStr("dev-patient-key")
    CLINICIAN_API_KEY: SecretStr = SecretStr("dev-clinician-key")

    # Safety & loop controls (docs/GUARDRAILS_AND_SAFETY.md)
    PHI_REDACTION_ENABLED: bool = True
    MAX_GRAPH_STEPS: int = 25
    MAX_TOKENS_PER_THREAD: int = 60_000
    MAX_AGENT_VISITS: int = 6  # per agent per thread, then escalate
    INTAKE_MAX_FOLLOWUPS: int = 4  # then intake marks the record complete with what it has
    CRISIS_LINE: str = "the 988 Suicide & Crisis Lifeline (call or text 988 in the US)"

    # Memory (docs/MEMORY_SCHEMA.md)
    THREAD_RETENTION_DAYS: int = 90
    PATIENT_MEMORY_TTL_DAYS: int = 365
    RETRIEVAL_MAX_DISTANCE: float = 0.35

    @model_validator(mode="after")
    def _safety_checks(self) -> "Settings":
        if not self.PHI_REDACTION_ENABLED and self.ENV != "local":
            raise ValueError("PHI_REDACTION_ENABLED=false is only allowed when ENV=local")
        if self.ENV == "prod" and self.CLINICIAN_API_KEY.get_secret_value().startswith("dev-"):
            raise ValueError("Set real PATIENT_API_KEY / CLINICIAN_API_KEY in prod")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


class FrontendSettings(BaseSettings):
    """What the Streamlit app needs: the API address and keys, never the LLM keys."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    API_URL: str = "http://localhost:8000"
    PATIENT_API_KEY: SecretStr = SecretStr("dev-patient-key")
    CLINICIAN_API_KEY: SecretStr = SecretStr("dev-clinician-key")


@lru_cache
def get_frontend_settings() -> FrontendSettings:
    return FrontendSettings()
