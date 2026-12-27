from pathlib import Path

import pytest

from app.core.config import AISettings, AppSettings, AuthSettings, DatabaseSettings, LimitSettings

SECRET = "s" * 32


def isolate_settings(monkeypatch: pytest.MonkeyPatch, directory: Path) -> None:
    """Hide the developer's variables and .env file: only what the test sets is seen."""
    for settings in (AISettings, AppSettings, AuthSettings, DatabaseSettings, LimitSettings):
        for field in settings.model_fields:
            monkeypatch.delenv(field.upper(), raising=False)
    monkeypatch.chdir(directory)
