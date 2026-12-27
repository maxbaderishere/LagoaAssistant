"""Endpoint that lists the AI models."""

from fastapi import APIRouter

from app.modules.models.dependencies import ModelRegistryDep
from app.modules.models.schemas import ModelOut, ModelsResponse

router = APIRouter(prefix="/api/models", tags=["models"])


@router.get("")
async def list_models(registry: ModelRegistryDep) -> ModelsResponse:
    """Return the models users can pick and the default one."""
    return ModelsResponse(
        default=registry.default_id, models=[ModelOut.model_validate(info) for info in registry.models]
    )
