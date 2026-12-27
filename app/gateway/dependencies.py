"""FastAPI dependencies of the gateway."""

from typing import Annotated

from fastapi import Depends, Request

from app.gateway.service import InferenceService
from app.modules.limits.dependencies import LimitServiceDep
from app.modules.models.dependencies import ModelRegistryDep


def get_inference_service(
    request: Request, limits: LimitServiceDep, registry: ModelRegistryDep
) -> InferenceService:
    """Return the service that asks the models, with the limits of the request's session."""
    return InferenceService(limits, registry, request.app.state.ai_settings)


InferenceServiceDep = Annotated[InferenceService, Depends(get_inference_service)]
