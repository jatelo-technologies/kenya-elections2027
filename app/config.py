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
    # The only account allowed to change site content (candidates, images, station register, users).
    super_admin: str = "eokoth2019@gmail.com"
    bootstrap_admin_user: str = ""
    bootstrap_admin_password: str = ""
    # Seconds between automatic snapshot publishes (0 = off). Use 30 in production.
    snapshot_interval: int = 0

    # Validation bounds
    max_plausible_votes_per_station: int = 5000
    ocr_low_confidence: float = 0.80
    phash_distance_threshold: int = 5

    # Labels shown on every public page
    public_label: str = "Verified from polling-station result forms."
    race: str = "presidential"
    form_name: str = "Form 34A"  # confirm 2027 form name against IEBC gazette

    # Election day (Kenya: second Tuesday of August, polls 06:00-17:00 EAT). Used by the public countdown.
    # Change with KE_ELECTION_OPENS_AT / KE_ELECTION_CLOSES_AT if IEBC gazettes a different date.
    election_opens_at: str = "2027-08-10T06:00:00+03:00"
    election_closes_at: str = "2027-08-10T17:00:00+03:00"
    election_name: str = "Kenya General Election 2027"

    # Load the bundled IEBC register (app/reference/iebc_registry_2017.csv) when the station table is empty.
    # Replace it with the gazetted 2027 register: `python -m app.cli import-registry <csv> --replace`.
    autoload_registry: bool = True
    # Voting areas that are not among the 47 counties (they vote for President only).
    special_areas: str = "Diaspora,Prisons"


    @field_validator("database_url")
    @classmethod
    def _normalise_db(cls, v: str) -> str:
        # Railway/Heroku style URLs -> SQLAlchemy + psycopg 3 driver
        for old in ("postgres://", "postgresql://"):
            if v.startswith(old):
                return "postgresql+psycopg://" + v[len(old):]
        return v


settings = Settings()
