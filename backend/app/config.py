from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    supabase_url: str | None = None
    supabase_publishable_key: str | None = None
    supabase_secret_key: SecretStr | None = None
    supabase_db_url: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None

    classifier_model: str | None = None
    safety_model: str | None = None
    extraction_model: str | None = None
    reconciliation_model: str | None = None
    completeness_model: str | None = None
    question_generation_model: str | None = None
    summarization_model: str | None = None
    simulated_patient_model: str | None = None
