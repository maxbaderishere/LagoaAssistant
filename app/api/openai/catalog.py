"""The single, explicitly selected route for the first external client."""

from dataclasses import dataclass

from app.core.config import AISettings
from app.infrastructure.ai.registry import ModelRegistry
from app.providers.compatible import CompatibleProvider


@dataclass(frozen=True, slots=True)
class Route:
    provider: CompatibleProvider
    local: bool


def coding_route(settings: AISettings, registry: ModelRegistry) -> Route | None:
    for model in registry.models:
        if model.id != settings.v1_model:
            continue
        if model.provider == "groq" and settings.groq_api_key:
            return Route(
                CompatibleProvider(
                    "https://api.groq.com/openai/v1",
                    settings.groq_api_key.get_secret_value(),
                    model.id,
                    settings.answer_timeout,
                ),
                False,
            )
        if model.provider == "ollama":
            return Route(
                CompatibleProvider(
                    settings.ollama_url.rstrip("/") + "/v1", None, model.id, settings.answer_timeout
                ),
                True,
            )
    return None
