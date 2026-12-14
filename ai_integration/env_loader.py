"""
Shared environment loader and database exceptions for SamarthX AI integration.
"""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_ENV_LOADED = False


class DatabaseQueryError(RuntimeError):
    """Raised when querying PostgreSQL fails so callers never return fabricated zero counts."""


def load_project_env(force: bool = False) -> bool:
    """Load `<PROJECT_ROOT>/.env` once without overriding existing process env vars."""
    global _ENV_LOADED
    if _ENV_LOADED and not force:
        return True

    env_path = PROJECT_ROOT / ".env"
    try:
        from dotenv import load_dotenv  # type: ignore

        if env_path.exists():
            load_dotenv(dotenv_path=env_path, override=False)
        _ENV_LOADED = True
        return True
    except Exception:
        return False
