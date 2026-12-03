"""Model role configuration, profiles and OpenAI-compatible clients."""

from critical_path.models.client import (
    ChatModel,
    EmbeddingModel,
    ModelCallError,
    ModelResponse,
    create_chat_model,
    create_embedding_model,
    model_settings_from_environment,
)
from critical_path.models.profiles import (
    ClientProfile,
    check_schema,
    load_profiles,
    request_schema,
)
from critical_path.models.register import (
    ModelRegister,
    RegisteredModel,
    ServingProfile,
    load_model_register,
)
from critical_path.models.roles import ModelRole, cost, load_model_roles

__all__ = [
    "ChatModel",
    "ClientProfile",
    "EmbeddingModel",
    "ModelCallError",
    "ModelRegister",
    "ModelResponse",
    "ModelRole",
    "RegisteredModel",
    "ServingProfile",
    "check_schema",
    "cost",
    "create_chat_model",
    "create_embedding_model",
    "load_model_roles",
    "load_model_register",
    "load_profiles",
    "model_settings_from_environment",
    "request_schema",
]
