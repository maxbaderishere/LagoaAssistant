"""Bodies of the models endpoint."""

from pydantic import BaseModel, ConfigDict


class ModelOut(BaseModel):
    """A model the user can pick."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    provider: str


class ModelsResponse(BaseModel):
    """Available models and the one used by default; ``default`` is null when there are none."""

    default: str | None
    models: list[ModelOut]
