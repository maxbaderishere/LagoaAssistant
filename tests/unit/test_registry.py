"""Which models are available, who does the helper roles and how the clients are created."""

import logging
from collections.abc import Callable

import pytest

from app.core.config import AISettings, ChatModelSpec, HelperModelSpec, HelperRole, Provider
from app.core.exceptions import NoModelsError, UnknownModelError
from app.infrastructure.ai import registry as registry_module
from app.infrastructure.ai.registry import ModelInfo, ModelRegistry, create_registry
from tests.fakes import FakeAI

ONE = ModelInfo("one", "One", "groq")
TWO = ModelInfo("two", "Two", "gemini")

GROQ = ChatModelSpec(provider="groq", model="groq-model", name="Groq model")
LOCAL = ChatModelSpec(provider="ollama", model="llama3.2", name="Llama")

type PullModels = Callable[..., None]


def make_registry(*models: ModelInfo, default: str = "one") -> ModelRegistry:
    registry = ModelRegistry(default, {})
    for info in models:
        registry.add_chat_model(info, FakeAI(info.name))
    return registry


# ---------- choosing a chat model ----------


def test_models_keep_the_order_they_were_added_in() -> None:
    assert make_registry(TWO, ONE).models == [TWO, ONE]


def test_preferred_model_is_the_default() -> None:
    assert make_registry(TWO, ONE).default_id == "one"


def test_first_model_is_the_default_when_the_preferred_one_is_missing() -> None:
    assert make_registry(TWO, ONE, default="gone").default_id == "two"


def test_no_default_without_models() -> None:
    assert make_registry().default_id is None


@pytest.mark.parametrize(("asked", "given"), [("two", "two"), (None, "one"), ("", "one")])
async def test_get_returns_the_model_asked_for_or_the_default(asked: str | None, given: str) -> None:
    registry = ModelRegistry("one", {})
    clients = {"one": FakeAI(), "two": FakeAI()}
    registry.add_chat_model(ONE, clients["one"])
    registry.add_chat_model(TWO, clients["two"])

    model_id, client = registry.get(asked)

    assert model_id == given
    assert client is clients[given]


def test_get_rejects_an_unknown_model() -> None:
    with pytest.raises(UnknownModelError, match="three"):
        make_registry(ONE).get("three")


def test_get_without_any_model() -> None:
    with pytest.raises(NoModelsError):
        make_registry().get()


# ---------- helper roles ----------


@pytest.mark.parametrize("fallback", [None, "chat"])
def test_helper_model_does_its_role(fallback: str | None) -> None:
    spec = HelperModelSpec.model_validate({"provider": "groq", "model": "helper", "fallback": fallback})
    registry = ModelRegistry("one", {"title": spec})
    helper = FakeAI()
    registry.add_helper("title", helper)

    assert registry.helper("title", FakeAI()) is helper


@pytest.mark.parametrize("helpers", [{}, {"summary": None}])
def test_role_without_a_model_is_done_by_the_chat(
    helpers: dict[HelperRole, HelperModelSpec | None],
) -> None:
    chat = FakeAI()

    assert ModelRegistry("one", helpers).helper("summary", chat) is chat


def test_missing_helper_falls_back_to_the_chat() -> None:
    chat = FakeAI()
    spec = HelperModelSpec(provider="groq", model="helper", fallback="chat")

    assert ModelRegistry("one", {"title": spec}).helper("title", chat) is chat


def test_role_is_skipped_when_its_model_is_missing_and_has_no_fallback() -> None:
    spec = HelperModelSpec(provider="groq", model="helper")

    assert ModelRegistry("one", {"quick_replies": spec}).helper("quick_replies", FakeAI()) is None


async def test_close_closes_chat_and_helper_clients() -> None:
    registry = ModelRegistry("one", {})
    chat, helper = FakeAI(), FakeAI()
    registry.add_chat_model(ONE, chat)
    registry.add_helper("title", helper)

    await registry.close()

    assert chat.closed
    assert helper.closed


# ---------- create_registry ----------


class RecordedClient(FakeAI):
    """Stands in for a provider's client and keeps the arguments it was created with."""

    def __init__(self, *args: object) -> None:
        super().__init__()
        self.args = args


@pytest.fixture
def pull_models(monkeypatch: pytest.MonkeyPatch) -> PullModels:
    """Set the models Ollama has; it must be asked at the address of the settings."""

    def pull(*names: str) -> None:
        async def list_models(base_url: str) -> frozenset[str]:
            assert base_url == "http://ollama:1"
            return frozenset(names)

        monkeypatch.setattr(registry_module, "list_local_models", list_models)

    pull()
    return pull


def make_settings(**values: object) -> AISettings:
    defaults: dict[str, object] = {
        "groq_api_key": None,
        "gemini_api_key": None,
        "anthropic_api_key": None,
        "ollama_url": "http://ollama:1",
        "helper_models": {},
        "max_answer_tokens": 77,
        "answer_timeout": 5.0,
    }
    return AISettings.model_validate(defaults | values)


@pytest.mark.parametrize(
    ("provider", "client_class", "first_argument"),
    [
        ("groq", "GroqClient", "groq-key"),
        ("gemini", "GeminiClient", "gemini-key"),
        ("claude", "ClaudeClient", "claude-key"),
        ("ollama", "OllamaClient", "http://ollama:1"),
    ],
)
async def test_model_gets_the_client_of_its_provider(
    pull_models: PullModels,
    monkeypatch: pytest.MonkeyPatch,
    provider: Provider,
    client_class: str,
    first_argument: str,
) -> None:
    pull_models("some-model")
    monkeypatch.setattr(registry_module, client_class, RecordedClient)
    spec = ChatModelSpec(provider=provider, model="some-model", name="Some model")

    registry = await create_registry(
        make_settings(
            groq_api_key="groq-key",
            gemini_api_key="gemini-key",
            anthropic_api_key="claude-key",
            chat_models=[spec],
        )
    )

    _, client = registry.get("some-model")
    assert isinstance(client, RecordedClient)
    assert client.args == (first_argument, "some-model", 77, 5.0)
    assert registry.models == [ModelInfo("some-model", "Some model", provider)]


@pytest.mark.parametrize("provider", ["groq", "gemini", "claude"])
async def test_cloud_model_without_a_key_is_left_out(
    pull_models: PullModels, caplog: pytest.LogCaptureFixture, provider: Provider
) -> None:
    spec = ChatModelSpec(provider=provider, model="some-model", name="Some model")

    with caplog.at_level(logging.WARNING):
        registry = await create_registry(make_settings(chat_models=[spec]))

    assert registry.models == []
    assert f"some-model ({provider}) is not available" in caplog.text


@pytest.mark.parametrize(
    ("pulled", "wanted", "available"),
    [
        ("llama3.2:latest", "llama3.2", True),
        ("llama3.2:latest", "llama3.2:latest", True),
        ("llama3.2:1b", "llama3.2:1b", True),
        ("llama3.2:1b", "llama3.2", False),
        ("llama3.2:latest", "llama3.2:1b", False),
    ],
)
async def test_local_model_must_be_pulled(
    pull_models: PullModels, pulled: str, wanted: str, available: bool
) -> None:
    pull_models(pulled)
    spec = ChatModelSpec(provider="ollama", model=wanted, name="Llama")

    registry = await create_registry(make_settings(chat_models=[spec]))

    assert [model.id for model in registry.models] == ([wanted] if available else [])


async def test_default_model_comes_from_the_settings(pull_models: PullModels) -> None:
    pull_models("llama3.2")

    registry = await create_registry(
        make_settings(groq_api_key="key", chat_models=[GROQ, LOCAL], default_model="llama3.2")
    )

    assert registry.default_id == "llama3.2"


async def test_helpers_are_created_from_the_settings(
    pull_models: PullModels, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pull_models("helper")
    monkeypatch.setattr(registry_module, "OllamaClient", RecordedClient)
    helpers = {
        "title": HelperModelSpec(provider="ollama", model="helper"),
        "quick_replies": HelperModelSpec(provider="ollama", model="not-pulled"),
        "summary": None,
    }

    with caplog.at_level(logging.WARNING):
        registry = await create_registry(make_settings(chat_models=[], helper_models=helpers))

    chat = FakeAI()
    title = registry.helper("title", chat)
    assert isinstance(title, RecordedClient)
    assert title.args[1] == "helper"
    assert registry.helper("quick_replies", chat) is None
    assert registry.helper("summary", chat) is chat
    assert registry.models == []
    assert [record.getMessage() for record in caplog.records] == [
        "Helper model not-pulled (ollama) for quick_replies is not available"
    ]


async def test_missing_default_model_is_reported(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def no_models(base_url: str) -> frozenset[str]:
        return frozenset()

    monkeypatch.setattr("app.infrastructure.ai.registry.list_local_models", no_models)
    settings = AISettings.model_validate({"groq_api_key": "key", "default_model": "typo"})

    registry = await create_registry(settings)

    assert registry.default_id == "qwen/qwen3.8-27b"
    assert "The default model typo is not available" in caplog.text
