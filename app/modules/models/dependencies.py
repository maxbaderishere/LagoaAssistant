"""FastAPI dependencies of the AI models."""

from typing import Annotated

from fastapi import Depends, Request

from app.infrastructure.ai.registry import ModelRegistry


def get_model_registry(request: Request) -> ModelRegistry:
    """Return the registry created at startup."""
    registry: ModelRegistry = request.app.state.models
    return registry


ModelRegistryDep = Annotated[ModelRegistry, Depends(get_model_registry)]
