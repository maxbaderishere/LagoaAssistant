"""Settings: where the values come from, the defaults and what is refused at startup."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsError

from app.core.config import (
    AISettings,
    AppSettings,
    AuthSettings,
    DatabaseSettings,
    HelperModelSpec,
    LimitSettings,
    from_env,
)
from tests.settings import SECRET, isolate_settings


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolate_settings(monkeypatch, tmp_path)


# ---------- sources ----------


def test_env_file_is_read(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("MESSAGES_PER_DAY=7\nPOSTGRES_PASSWORD=not-a-setting\n")

    assert LimitSettings().messages_per_day == 7


def test_environment_wins_over_the_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("MESSAGES_PER_DAY=7\n")
    monkeypatch.setenv("MESSAGES_PER_DAY", "8")

    assert LimitSettings().messages_per_day == 8


def test_empty_variables_mean_the_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("GROQ_API_KEY=\nMAX_ANSWER_TOKENS=\n")
    monkeypatch.setenv("CHAT_MODELS", "")

    settings = AISettings()

    assert settings.groq_api_key is None
    assert settings.max_answer_tokens == 4096
    assert settings.chat_models


# ---------- required settings ----------


def test_database_url_is_required() -> None:
    with pytest.raises(ValidationError, match="database_url"):
        from_env(DatabaseSettings)


@pytest.mark.parametrize("secret", [None, "", SECRET[1:]])
def test_missing_or_short_jwt_secret_is_refused(monkeypatch: pytest.MonkeyPatch, secret: str | None) -> None:
    if secret is not None:
        monkeypatch.setenv("JWT_SECRET", secret)

    with pytest.raises(ValidationError, match="jwt_secret"):
        from_env(AuthSettings)


def test_jwt_secret_of_32_characters_is_enough(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", SECRET)

    assert from_env(AuthSettings).jwt_secret.get_secret_value() == SECRET


# ---------- secrets ----------


def test_secrets_are_hidden_when_settings_are_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", SECRET)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://lagoa:hunter2@db/lagoa")
    for name in ("GROQ_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(name, "hunter2")

    printed = f"{from_env(AuthSettings)!r} {from_env(DatabaseSettings)!r} {AISettings()!r}"

    assert SECRET not in printed
    assert "hunter2" not in printed


def test_refused_jwt_secret_is_not_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "hunter2")

    with pytest.raises(ValidationError) as caught:
        from_env(AuthSettings)

    assert "hunter2" not in str(caught.value)


def test_missing_setting_does_not_print_the_others(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("GROQ_API_KEY=hunter2\n")

    with pytest.raises(ValidationError) as caught:
        from_env(DatabaseSettings)

    assert "hunter2" not in str(caught.value)


# ---------- values ----------


def test_models_are_read_as_json(monkeypatch: pytest.MonkeyPatch) -> None:
    model = {"provider": "claude", "model": "claude-x", "name": "Claude"}
    helpers = {"title": None, "summary": {"provider": "groq", "model": "small", "fallback": "chat"}}
    monkeypatch.setenv("CHAT_MODELS", json.dumps([model]))
    monkeypatch.setenv("HELPER_MODELS", json.dumps(helpers))

    settings = AISettings()

    assert [spec.model_dump() for spec in settings.chat_models] == [model]
    assert settings.helper_models == {
        "title": None,
        "summary": HelperModelSpec(provider="groq", model="small", fallback="chat"),
    }


def test_default_model_is_one_of_the_chat_models() -> None:
    settings = AISettings()

    assert settings.default_model in {spec.model for spec in settings.chat_models}


def test_cors_origins_are_read_as_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:5173"]')

    assert AppSettings().cors_origins == ["http://localhost:5173"]


def test_no_origin_is_allowed_by_default() -> None:
    assert AppSettings().cors_origins == []


@pytest.mark.parametrize(
    ("settings", "name", "value"),
    [
        (AISettings, "CHAT_MODELS", '[{"provider": "openai", "model": "m", "name": "M"}]'),
        (AISettings, "HELPER_MODELS", '{"titel": null}'),
        (AISettings, "HELPER_MODELS", '{"title": {"provider": "groq", "model": "m", "fallback": "skip"}}'),
        (AISettings, "ANSWER_TIMEOUT", "0"),
        (AISettings, "KEEP_LAST", "0"),
        (LimitSettings, "MESSAGES_PER_MINUTE", "0"),
        (LimitSettings, "TOKENS_PER_DAY", "-1"),
        (LimitSettings, "LOGIN_ATTEMPTS", "many"),
        (AppSettings, "CORS_ORIGINS", "http://localhost:5173"),
    ],
)
def test_wrong_value_is_refused(
    monkeypatch: pytest.MonkeyPatch, settings: type[BaseSettings], name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises((ValidationError, SettingsError), match=name.lower()):
        from_env(settings)


def test_models_with_one_name_are_refused() -> None:
    twin = {"provider": "groq", "model": "twin", "name": "Twin"}

    with pytest.raises(ValidationError, match="listed once"):
        AISettings.model_validate({"chat_models": [twin, twin]})


@pytest.mark.parametrize("url", ["postgresql+psycopg://lagoa@localhost/lagoa", "sqlite+aiosqlite://"])
def test_only_the_async_postgres_driver_is_accepted(url: str) -> None:
    with pytest.raises(ValidationError, match=r"postgresql\+asyncpg"):
        DatabaseSettings.model_validate({"database_url": url})


def test_token_lifetime_that_would_overflow_a_date_is_refused() -> None:
    with pytest.raises(ValidationError):
        AuthSettings.model_validate({"jwt_secret": SECRET, "access_token_minutes": 5_000_000_000})
