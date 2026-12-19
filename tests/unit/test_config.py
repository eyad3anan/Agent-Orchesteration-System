import pytest
from pydantic import ValidationError

from app.config import Settings

KEYS = {"GEMINI_API_KEY": "g", "GROQ_API_KEY": "q"}


def make(**kw) -> Settings:
    return Settings(_env_file=None, **KEYS, **kw)


def test_defaults_load():
    s = make()
    assert s.MAX_GRAPH_STEPS == 25
    assert s.PHI_REDACTION_ENABLED is True


def test_missing_api_keys_fail(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_redaction_off_allowed_only_locally():
    make(ENV="local", PHI_REDACTION_ENABLED=False)
    with pytest.raises(ValidationError):
        make(ENV="prod", PHI_REDACTION_ENABLED=False, CLINICIAN_API_KEY="real")


def test_prod_rejects_dev_api_keys():
    with pytest.raises(ValidationError):
        make(ENV="prod")


def test_frontend_settings_need_no_llm_keys(monkeypatch):
    from app.config import FrontendSettings

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("API_URL", "http://api:8000")
    s = FrontendSettings(_env_file=None)
    assert s.API_URL == "http://api:8000" and s.PATIENT_API_KEY.get_secret_value()
