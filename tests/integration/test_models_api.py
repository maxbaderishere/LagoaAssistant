"""The list of models users may pick."""

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.infrastructure.ai.registry import ModelInfo, ModelRegistry
from tests.fakes import FakeAI

FIRST = ModelInfo("vendor/first", "First", "groq")
SECOND = ModelInfo("second:4b", "Second", "ollama")


async def test_models_are_listed_without_signing_in(anonymous: AsyncClient) -> None:
    response = await anonymous.get("/api/models")

    assert response.status_code == 200
    assert response.json() == {
        "default": "fake",
        "models": [{"id": "fake", "name": "Fake", "provider": "groq"}],
    }


@pytest.mark.parametrize(
    ("preferred", "default"), [("second:4b", "second:4b"), ("not available", "vendor/first")]
)
async def test_models_keep_their_order_and_default(
    app: FastAPI, anonymous: AsyncClient, preferred: str, default: str
) -> None:
    registry = ModelRegistry(preferred, {})
    for info in (FIRST, SECOND):
        registry.add_chat_model(info, FakeAI())
    app.state.models = registry

    body = (await anonymous.get("/api/models")).json()

    assert body["default"] == default
    assert [model["id"] for model in body["models"]] == ["vendor/first", "second:4b"]


async def test_no_models_have_no_default(app: FastAPI, anonymous: AsyncClient) -> None:
    app.state.models = ModelRegistry("fake", {})

    response = await anonymous.get("/api/models")

    assert response.status_code == 200
    assert response.json() == {"default": None, "models": []}
