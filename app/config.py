"""Runtime configuration. All values can be overridden with environment variables."""
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="KE_", extra="ignore")

    # SQLite for local dev/tests; use PostgreSQL in production:
    # KE_DATABASE_URL=postgresql+psycopg://user:pass@host/dbname
    database_url: str = Field(
        default="sqlite:///./data/tally.db",
        validation_alias=AliasChoices("KE_DATABASE_URL", "DATABASE_URL"),  # Railway sets DATABASE_URL
    )
    evidence_dir: Path = Path("./data/evidence")
    snapshot_dir: Path = Path("./data/snapshots")
    digest_dir: Path = Path("./data/digests")

    secret_key: str = "change-me-in-production"
    agent_keys: str = ""  # comma-separated upload keys issued to agents/observers
    token_ttl_minutes: int = 480

    # First-run admin (created only when no users exist). Remove the password after first login.
    bootstrap_admin_user: str = ""
    bootstrap_admin_password: str = ""
    # Seconds between automatic snapshot publishes (0 = off). Use 30 in production.
    snapshot_interval: int = 0

    # Validation bounds
    max_plausible_votes_per_station: int = 5000
    ocr_low_confidence: float = 0.80
    phash_distance_threshold: int = 5

    # Labels shown on every public page
    public_label: str = (
        "UNOFFICIAL. Verified from polling-station result forms. "
        "This tool does not declare winners."
    )
    race: str = "presidential"
    form_name: str = "Form 34A"  # confirm 2027 form name against IEBC gazette


    @field_validator("database_url")
    @classmethod
    def _normalise_db(cls, v: str) -> str:
        # Railway/Heroku style URLs -> SQLAlchemy + psycopg 3 driver
        for old in ("postgres://", "postgresql://"):
            if v.startswith(old):
                return "postgresql+psycopg://" + v[len(old):]
        return v


settings = Settings()
