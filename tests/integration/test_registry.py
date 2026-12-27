from app.core.config import AISettings, ChatModelSpec
from app.infrastructure.ai.registry import create_registry


async def test_cloud_models_work_when_ollama_does_not_run() -> None:
    settings = AISettings.model_validate(
        {
            "ollama_url": "http://127.0.0.1:0",
            "groq_api_key": "key",
            "chat_models": [
                ChatModelSpec(provider="ollama", model="llama3.2", name="Llama"),
                ChatModelSpec(provider="groq", model="groq-model", name="Groq model"),
            ],
            "helper_models": {},
            "default_model": "llama3.2",
        }
    )

    registry = await create_registry(settings)

    assert [model.id for model in registry.models] == ["groq-model"]
    assert registry.default_id == "groq-model"
    await registry.close()
