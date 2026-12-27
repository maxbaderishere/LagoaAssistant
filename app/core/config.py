"""Application settings, loaded from environment variables and the .env file."""

from typing import Literal

from pydantic import BaseModel, Field, PositiveFloat, PositiveInt, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_SECRET_LENGTH = 32
"""Shortest JWT secret accepted: HS256 needs a key of at least 256 bits."""

type Provider = Literal["groq", "gemini", "claude", "ollama"]
"""Where a model runs; ``app/infrastructure/ai/registry.py`` knows the client of each."""

type HelperRole = Literal["title", "quick_replies", "summary"]
"""Work a model does for the app rather than for the user."""

# An empty variable, as in a freshly copied .env.example, means the default
_ENV = SettingsConfigDict(
    env_file=".env",
    extra="ignore",
    env_ignore_empty=True,
    # An error at startup goes to the logs: it must not print the secrets
    hide_input_in_errors=True,
)


def from_env[S: BaseSettings](settings_class: type[S]) -> S:
    """Load settings whose required fields come only from the environment.

    Type checkers see required fields as constructor arguments; called through
    ``type[S]`` the class is checked against ``BaseSettings``, which has none.
    """
    return settings_class()


class DatabaseSettings(BaseSettings):
    """Where the database is. Separate, so Alembic runs without the other settings.

    Attributes:
        database_url: SQLAlchemy URL with the asyncpg driver. It holds a password, so it has no default.
    """

    model_config = _ENV

    database_url: SecretStr

    @field_validator("database_url")
    @classmethod
    def _is_async_postgres(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError("must start with postgresql+asyncpg://")
        return value


class AppSettings(BaseSettings):
    """Settings of the HTTP application.

    Attributes:
        cors_origins: Origins of front ends allowed to call the API from a browser, as a JSON list.
    """

    model_config = _ENV

    cors_origins: list[str] = []


class AuthSettings(BaseSettings):
    """Settings of sign-in.

    Attributes:
        jwt_secret: Key that signs the access tokens (HS256).
        access_token_minutes: Lifetime of an access token, up to a year.
    """

    model_config = _ENV

    jwt_secret: SecretStr = Field(min_length=MIN_SECRET_LENGTH)
    access_token_minutes: int = Field(default=60 * 24 * 7, ge=1, le=60 * 24 * 365)


class ChatModelSpec(BaseModel):
    """A model users chat with.

    Attributes:
        provider: Where the model runs.
        model: The provider's name of the model; also its id in the API.
        name: Label shown to users.
    """

    provider: Provider
    model: str
    name: str


class HelperModelSpec(BaseModel):
    """A model for one helper role.

    Attributes:
        provider: Where the model runs.
        model: The provider's name of the model.
        fallback: Who does the work when the model is not available: ``chat`` is the
            chat's own model, None skips the work.
    """

    provider: Provider
    model: str
    fallback: Literal["chat"] | None = None


class AISettings(BaseSettings):
    """Models, their API keys and how much of a conversation they see.

    Attributes:
        groq_api_key: Key of Groq; without it Groq models are not offered.
        gemini_api_key: Key of Google Gemini.
        anthropic_api_key: Key of Anthropic, for models of the ``claude`` provider.
        ollama_url: Address of the Ollama server with local models.
        chat_models: Models users may pick, as a JSON list in the environment.
        default_model: Model used when the user has not picked one.
        helper_models: Model of each helper role; a role set to null or missing is done by the
            chat's own model.
        max_answer_tokens: Longest answer a model may write, its reasoning included.
        answer_timeout: Seconds to wait for an answer; a local model on a CPU is slow.
        helper_timeout: Seconds to wait for a title, a summary or quick replies.
        keep_last: How many recent messages are never summarised, only sent word for word.
        summarise_every: How many older messages pile up before they are folded into the summary.
        max_context_chars: Characters of old messages sent along with a question; beyond it the older
            ones are shortened.
    """

    model_config = _ENV

    groq_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    ollama_url: str = "http://localhost:11434"
    # Explicit opt-in. The public "coding" alias never falls back to another model.
    v1_model: str | None = None

    chat_models: list[ChatModelSpec] = [
        ChatModelSpec(provider="groq", model="qwen/qwen3.8-27b", name="Qwen 3.8 27B"),
        ChatModelSpec(provider="gemini", model="gemini-3.6-flash", name="Gemini 3.6 Flash"),
        ChatModelSpec(provider="ollama", model="qwen3.5:4b", name="Qwen 3.5 4B"),
    ]
    default_model: str = "qwen/qwen3.8-27b"
    helper_models: dict[HelperRole, HelperModelSpec | None] = {
        "title": HelperModelSpec(provider="ollama", model="qwen3.5:4b", fallback="chat"),
        "quick_replies": HelperModelSpec(provider="ollama", model="qwen3.5:4b"),
        "summary": None,
    }

    max_answer_tokens: PositiveInt = 4096
    answer_timeout: PositiveFloat = 300.0
    helper_timeout: PositiveFloat = 60.0
    keep_last: PositiveInt = 10
    summarise_every: PositiveInt = 10
    max_context_chars: PositiveInt = 30_000

    @field_validator("chat_models")
    @classmethod
    def _unique_models(cls, value: list[ChatModelSpec]) -> list[ChatModelSpec]:
        if len({spec.model for spec in value}) < len(value):
            raise ValueError("every model must be listed once: its name is its id")
        return value


class LimitSettings(BaseSettings):
    """Limits that keep one user, or a crowd of fake ones, from spending all the tokens.

    A "day" is 24 hours from the first use, not a calendar day.

    Attributes:
        messages_per_minute: Questions one user may send in a minute.
        messages_per_day: Questions one user may send in a day.
        suggestions_per_minute: Times one user may ask for quick replies in a minute.
        tokens_per_day: Tokens of paid providers one user may spend in a day.
        total_tokens_per_day: Tokens of paid providers all users together may spend in a day.
        registrations_per_hour: Attempts to sign up from one address in an hour.
        accounts_per_day: Accounts made from one address in a day: each brings a token budget of its own.
        login_attempts: Failed sign-ins to one login from one address before it is locked.
        login_attempts_per_ip: Sign-ins from one address to any login.
        login_window_seconds: How long sign-ins are counted and the lock lasts.
    """

    model_config = _ENV

    messages_per_minute: PositiveInt = 10
    messages_per_day: PositiveInt = 200
    suggestions_per_minute: PositiveInt = 20
    tokens_per_day: PositiveInt = 100_000
    total_tokens_per_day: PositiveInt = 1_000_000
    registrations_per_hour: PositiveInt = 10
    accounts_per_day: PositiveInt = 5
    login_attempts: PositiveInt = 10
    login_attempts_per_ip: PositiveInt = 100
    login_window_seconds: PositiveInt = 900
