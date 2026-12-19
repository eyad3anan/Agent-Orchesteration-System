"""The only place environment variables are read (see CLAUDE.md)."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ENV: Literal["local", "test", "prod"] = "local"

    # LLM providers
    GEMINI_API_KEY: SecretStr
    GROQ_API_KEY: SecretStr
    GEMINI_MODEL: str = "gemini-3.8-flash"
    GEMINI_FAST_MODEL: str = "gemini-3.5-flash-lite"
    GROQ_MODEL: str = "openai/gpt-oss-120b"
    GROQ_FAST_MODEL: str = "openai/gpt-oss-20b"
    GEMINI_EMBEDDING_MODEL: str = "gemini-embedding-001"

    # Infrastructure
    DATABASE_URL: str = "postgresql://careflow:careflow@localhost:5432/careflow"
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
