"""The models the app can use now: those of the chats and those of the helper roles."""

import asyncio
import logging
from dataclasses import dataclass

from pydantic import SecretStr

from app.core.config import AISettings, ChatModelSpec, HelperModelSpec, HelperRole, Provider
from app.core.exceptions import NoModelsError, UnknownModelError
from app.infrastructure.ai.claude import ClaudeClient
from app.infrastructure.ai.client import AIClient
from app.infrastructure.ai.gemini import GeminiClient
from app.infrastructure.ai.groq import GroqClient
from app.infrastructure.ai.ollama import OllamaClient, list_local_models

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ModelInfo:
    """A model as users see it when they pick one."""

    id: str
    name: str
    provider: str


class ModelRegistry:
    """Keeps a client for every available model and returns the one asked for."""

    def __init__(self, default_id: str, helpers: dict[HelperRole, HelperModelSpec | None]) -> None:
        """Create an empty registry.

        Args:
            default_id: Model to prefer when the user has not picked one.
            helpers: Model of each helper role, as in ``AISettings.helper_models``.
        """
        self._preferred_id = default_id
        self._helpers = helpers
        self._models: dict[str, ModelInfo] = {}
        self._clients: dict[str, AIClient] = {}
        self._helper_clients: dict[HelperRole, AIClient] = {}

    def add_chat_model(self, info: ModelInfo, client: AIClient) -> None:
        """Add a model users may pick."""
        self._models[info.id] = info
        self._clients[info.id] = client

    def add_helper(self, role: HelperRole, client: AIClient) -> None:
        """Add the client of a helper role."""
        self._helper_clients[role] = client

    @property
    def models(self) -> list[ModelInfo]:
        """The models users may pick, in the order they were added."""
        return list(self._models.values())

    @property
    def default_id(self) -> str | None:
        """Id of the preferred model, or of the first one if it is not available; None without models."""
        if self._preferred_id in self._models:
            return self._preferred_id
        return next(iter(self._models), None)

    def get(self, model_id: str | None = None) -> tuple[str, AIClient]:
        """Return the id and the client of a model, the default one if no id is given.

        Raises:
            NoModelsError: No model is available at all.
            UnknownModelError: There is no such model.
        """
        model_id = model_id or self.default_id
        if model_id is None:
            raise NoModelsError("No AI model is available")
        if model_id not in self._clients:
            raise UnknownModelError(f"Unknown model: {model_id}")
        return model_id, self._clients[model_id]

    def helper(self, role: HelperRole, chat_client: AIClient) -> AIClient | None:
        """Return the client that does a helper role for a chat, or None to skip the work.

        Args:
            role: The work to do.
            chat_client: Client of the chat's own model: it does the roles that have no model of
                their own and those that fall back to it.
        """
        spec = self._helpers.get(role)
        if spec is None:
            return chat_client
        if role in self._helper_clients:
            return self._helper_clients[role]
        return chat_client if spec.fallback == "chat" else None

    async def close(self) -> None:
        """Close the connections of every client."""
        clients = [*self._clients.values(), *self._helper_clients.values()]
        await asyncio.gather(*(client.close() for client in clients))


def _create_client(
    spec: ChatModelSpec | HelperModelSpec, settings: AISettings, local_models: frozenset[str]
) -> AIClient | None:
    """Create the client of a model, or None if the model cannot be used now."""
    if spec.provider == "ollama":
        # "llama3.2" in the settings is "llama3.2:latest" in Ollama
        if not local_models & {spec.model, f"{spec.model}:latest"}:
            return None
        return OllamaClient(
            settings.ollama_url, spec.model, settings.max_answer_tokens, settings.answer_timeout
        )
    cloud: dict[Provider, tuple[type[GroqClient | GeminiClient | ClaudeClient], SecretStr | None]] = {
        "groq": (GroqClient, settings.groq_api_key),
        "gemini": (GeminiClient, settings.gemini_api_key),
        "claude": (ClaudeClient, settings.anthropic_api_key),
    }
    client_class, key = cloud[spec.provider]
    if key is None:
        return None
    return client_class(
        key.get_secret_value(), spec.model, settings.max_answer_tokens, settings.answer_timeout
    )


async def create_registry(settings: AISettings) -> ModelRegistry:
    """Create the clients of every model from the settings that can be used right now.

    A cloud model needs the API key of its provider, a local one must be pulled into a running Ollama.
    """
    local_models = await list_local_models(settings.ollama_url)
    registry = ModelRegistry(settings.default_model, settings.helper_models)
    for spec in settings.chat_models:
        if client := _create_client(spec, settings, local_models):
            registry.add_chat_model(ModelInfo(spec.model, spec.name, spec.provider), client)
        else:
            logger.warning("Model %s (%s) is not available", spec.model, spec.provider)
    for role, helper in settings.helper_models.items():
        if helper is None:
            continue
        if client := _create_client(helper, settings, local_models):
            registry.add_helper(role, client)
        else:
            logger.warning(
                "Helper model %s (%s) for %s is not available", helper.model, helper.provider, role
            )
    if registry.models and registry.default_id != settings.default_model:
        logger.warning(
            "The default model %s is not available, using %s", settings.default_model, registry.default_id
        )
    return registry
