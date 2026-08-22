"""Application settings, loaded from environment (prefix ESXI_MGR_) or .env."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)


def _load_or_create_secret() -> str:
    """Persist a random signing key so sessions survive a restart."""
    key_file = DATA_DIR / "secret.key"
    if key_file.exists():
        value = key_file.read_text(encoding="utf-8").strip()
        if value:
            return value
    value = secrets.token_urlsafe(48)
    key_file.write_text(value, encoding="utf-8")
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass  # Windows filesystems may not support this
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ESXI_MGR_", env_file=".env", extra="ignore"
    )

    host: str = "0.0.0.0"
    port: int = 8000
    secret_key: str = ""
    session_timeout: int = 60          # minutes of inactivity
    verify_ssl: bool = False           # ESXi hosts ship self-signed certs
    db_url: str = f"sqlite:///{(DATA_DIR / 'esxi_manager.db').as_posix()}"
    perf_history: int = 60             # samples kept per metric in memory

    def resolved_secret(self) -> str:
        return self.secret_key or _load_or_create_secret()


settings = Settings()
SECRET_KEY = settings.resolved_secret()
