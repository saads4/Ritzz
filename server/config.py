"""Settings for RITZZ Core, read once from the environment.

Everything has a working default so a fresh clone starts with no setup: SQLite
in `data/`, a dev signing key, and the Next.js dev server as the allowed
origin. Point DATABASE_URL at PostgreSQL (including a Supabase connection
string) and the same code runs unchanged.
"""
import os
import secrets
from functools import lru_cache
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
HARNESS_DIR = BASE_DIR / "Harness"


def _env(name: str, default: str = "") -> str:
    """Read a RITZZ_* setting, still accepting the older FORGE_* spelling."""
    return os.getenv(f"RITZZ_{name}", os.getenv(f"FORGE_{name}", default))


def _flag(name: str, default: bool) -> bool:
    """Read a boolean setting written as true/false, 1/0, yes/no."""
    raw = _env(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


class Settings:
    """Resolved configuration shared by every part of the service."""

    def __init__(self) -> None:
        """Work out paths, database, auth, and model settings up front."""
        self.base_dir = BASE_DIR
        self.harness_dir = HARNESS_DIR

        data_dir = _env("DATA_DIR") or str(BASE_DIR / "data")
        self.data_dir = Path(data_dir).resolve()
        self.workspaces_dir = self.data_dir / "workspaces"

        url = _env("DATABASE_URL")
        if not url:
            url = f"sqlite:///{(self.data_dir / 'ritzz.db').as_posix()}"
        # SQLAlchemy wants postgresql://, but psql-style URLs are common.
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql://", 1)
        self.database_url = url

        self.secret_key = _env("SECRET_KEY") or self._local_secret()
        self.session_cookie = "ritzz_session"
        self.session_hours = int(_env("SESSION_HOURS", "72"))
        self.allow_signup = _flag("ALLOW_SIGNUP", True)

        origins = _env("ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
        self.allowed_origins = [item.strip() for item in origins.split(",") if item.strip()]

        self.model = _env("MODEL", "qwen3:4b")
        self.embed_model = _env("EMBED_MODEL", "nomic-embed-text")
        self.executor_url = os.getenv("EXECUTOR_URL", "http://localhost:4000")

        # How long an agent run waits for a collaborator to review a diff.
        self.approval_timeout_seconds = int(_env("APPROVAL_TIMEOUT", "900"))
        # How long a shared document may sit dirty before it is written to disk.
        self.flush_debounce_seconds = float(_env("FLUSH_DEBOUNCE", "2.0"))

    def _local_secret(self) -> str:
        """Keep a generated development key so sessions survive a restart.

        Nothing is hardcoded: the value is created once, stored outside the
        repository, and should be replaced by RITZZ_SECRET_KEY in deployment.
        """
        key_file = self.data_dir / ".session_key"
        try:
            if key_file.is_file():
                existing = key_file.read_text(encoding="utf-8").strip()
                if len(existing) >= 32:
                    return existing
            self.data_dir.mkdir(parents=True, exist_ok=True)
            generated = secrets.token_urlsafe(48)
            key_file.write_text(generated, encoding="utf-8")
            return generated
        except OSError:
            # Read-only disk: fall back to a per-process key.
            return secrets.token_urlsafe(48)

    @property
    def is_sqlite(self) -> bool:
        """True when running on the zero-setup local database."""
        return self.database_url.startswith("sqlite")

    def workspace_path(self, workspace_id: str) -> Path:
        """Where one workspace's working tree lives on the server."""
        return self.workspaces_dir / workspace_id

    def ensure_dirs(self) -> None:
        """Create the data directories the service writes into."""
        self.workspaces_dir.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """The one Settings instance used across the service."""
    return Settings()


settings = get_settings()
