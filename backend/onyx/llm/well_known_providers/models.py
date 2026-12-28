from pydantic import BaseModel, Field

from onyx.server.manage.llm.models import ModelConfigurationView


class SimpleKnownModel(BaseModel):
    name: str
    display_name: str | None = None


class WellKnownLLMProviderDescriptor(BaseModel):
    name: str

    known_models: list[ModelConfigurationView] = Field(default_factory=list)
    recommended_default_model: SimpleKnownModel | None = None


class TypeSafeModel(BaseModel):
    name: str = Field(min_length=1)
    description: str | None = None


class TypeSafeModelsResponse(BaseModel):
    models: list[TypeSafeModel]
