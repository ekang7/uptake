from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Repo root, locally and in the container (compose mounts it at /repo).
ROOT = Path(__file__).resolve().parents[2]
SONNET = "claude-sonnet-5-5"
HAIKU = "claude-haiku-5-5"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", env_ignore_empty=True)

    anthropic_api_key: str = ""
    supabase_url: str = ""
    supabase_publishable_key: str = ""
    supabase_secret_key: str = ""
    supabase_db_url: str = ""
    db_schema: str = "claude"
    api_token: str = ""  # empty: auth must reject every request

    budget_usd: float = 100
    # Outside the repo so all worktrees share one budget.
    spend_ledger_path: Path = Path.home() / ".local/state/uptake-claude/spend.json"

    relevance_classifier_model: str = HAIKU
    safety_model: str = HAIKU
    web_search_model: str = HAIKU  # forced tool_choice: Sonnet/Opus 5.5 reject it
    extractor_model: str = SONNET
    reconciler_model: str = SONNET
    completeness_model: str = SONNET
    question_gen_model: str = SONNET
    summarizer_model: str = SONNET
    simulated_patient_model: str = SONNET
