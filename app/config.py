"""Application configuration loaded from environment variables."""

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class Settings:
    """Runtime settings read from .env without hardcoding secrets."""

    def __init__(self) -> None:
        self.hindsight_api_key: str = os.getenv("HINDSIGHT_API_KEY", "").strip()
        self.hindsight_base_url: str = os.getenv(
            "HINDSIGHT_BASE_URL", "https://api.hindsight.vectorize.io"
        ).strip()
        self.hindsight_bank_id: str = os.getenv(
            "HINDSIGHT_BANK_ID", "incident-memory-agent-demo"
        ).strip()
        self.groq_api_key: str = os.getenv("GROQ_API_KEY", "").strip()
        self.primary_model: str = "openai/gpt-oss-120b"
        self.fallback_model: str = "qwen/qwen3-32b"
        self.use_applicability_engine: bool = (
            os.getenv("USE_APPLICABILITY_ENGINE", "false").strip().lower()
            in {"1", "true", "yes", "on"}
        )
        self.store_path: Path = BASE_DIR / "data" / "incidents_store.json"

    def validate(self) -> None:
        """Raise a clear error if required credentials are missing."""
        missing = []
        if not self.hindsight_api_key:
            missing.append("HINDSIGHT_API_KEY")
        if not self.hindsight_base_url:
            missing.append("HINDSIGHT_BASE_URL")
        if not self.groq_api_key:
            missing.append("GROQ_API_KEY")
        if missing:
            raise RuntimeError(
                f"Missing required environment variables in .env: {', '.join(missing)}"
            )


settings = Settings()
