"""Application settings, read from environment variables or a .env file."""

import os
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(BACKEND_DIR.parent / ".env", BACKEND_DIR / ".env"), extra="ignore"
    )

    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    # Storage. SQLite keeps local development free of extra services; use PostgreSQL in production.
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'docintel.db').as_posix()}"
    storage_dir: Path = BACKEND_DIR / "data" / "files"
    auto_migrate: bool = True

    # Background jobs. "local" runs a thread pool inside the API process.
    queue_backend: Literal["local", "celery"] = "local"
    redis_url: str = "redis://localhost:6379/0"
    local_workers: int = 2
    max_attempts: int = 3
    retry_seconds: float = 10
    stale_after_seconds: int = 180  # A running job without a heartbeat is taken over.
    queue_patience_seconds: int = 3600  # A waiting job without a worker is submitted again.

    # Security. API_KEYS holds "name:key" pairs separated by commas.
    api_keys: SecretStr = SecretStr("")
    cors_origins: str = "http://localhost:5173"
    max_upload_mb: int = 200
    max_files_per_upload: int = 50
    max_pdf_pages: int = 5000
    max_image_megapixels: int = 100
    max_sheet_rows: int = 200_000

    # OCR
    tesseract_cmd: str = ""
    ocr_languages: str = "eng"
    ocr_dpi: int = 200
    ocr_workers: int = os.cpu_count() or 2
    ocr_timeout_seconds: int = 60
    ocr_retry_below: float = 0.75

    # Extraction. "hybrid" calls the LLM only when the rules are unsure.
    extraction_mode: Literal["rules", "hybrid", "llm"] = "hybrid"
    llm_provider: Literal["none", "anthropic", "openai"] = "none"
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_base_url: str = ""
    llm_timeout_seconds: int = 60
    llm_concurrency: int = 4
    llm_max_chars: int = 24_000

    # Validation
    review_confidence: float = 0.6
    amount_tolerance: Decimal = Decimal("0.02")

    @model_validator(mode="after")
    def _check_production(self) -> "Settings":
        if self.environment == "production" and not self.key_owners:
            raise ValueError("API_KEYS must be set when ENVIRONMENT=production")
        if self.llm_provider != "none" and not self.llm_api_key.get_secret_value():
            raise ValueError("LLM_API_KEY must be set when LLM_PROVIDER is not 'none'")
        if self.llm_provider == "openai" and not self.llm_model:
            raise ValueError("LLM_MODEL must be set when LLM_PROVIDER=openai")
        return self

    @property
    def key_owners(self) -> dict[str, str]:
        """Map each API key to the name recorded in the audit trail."""
        pairs = (p.strip() for p in self.api_keys.get_secret_value().split(",") if p.strip())
        owners = {}
        for pair in pairs:
            name, separator, key = pair.partition(":")
            if not separator or not name or not key:
                raise ValueError("API_KEYS entries must look like name:key")
            owners[key] = name
        return owners

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    return Settings()
