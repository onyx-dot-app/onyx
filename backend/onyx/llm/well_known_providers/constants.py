from onyx.llm.constants import LlmProviderNames

OPENAI_PROVIDER_NAME = "openai"

BEDROCK_PROVIDER_NAME = "bedrock"


OLLAMA_PROVIDER_NAME = "ollama_chat"

LM_STUDIO_PROVIDER_NAME = "lm_studio"
LM_STUDIO_API_KEY_CONFIG_KEY = "LM_STUDIO_API_KEY"

LITELLM_PROXY_PROVIDER_NAME = "litellm_proxy"

BIFROST_PROVIDER_NAME = "bifrost"
# Which API surface a Bifrost provider targets; stored in custom_config.
BIFROST_API_MODE_CONFIG_KEY = "bifrost_api_mode"
BIFROST_API_MODE_CHAT_COMPLETIONS = "chat_completions"
BIFROST_API_MODE_RESPONSES = "responses"
BIFROST_DEFAULT_API_MODE = BIFROST_API_MODE_CHAT_COMPLETIONS

OPENAI_COMPATIBLE_PROVIDER_NAME = "openai_compatible"

NEBIUS_TOKENFACTORY_PROVIDER_NAME = "nebius_tokenfactory"

VERCEL_AI_GATEWAY_PROVIDER_NAME = "vercel_ai_gateway"
# Public, unauthenticated catalog; also litellm's default base for this provider.
VERCEL_AI_GATEWAY_DEFAULT_API_BASE = "https://ai-gateway.vercel.sh/v1"

TRUEFOUNDRY_PROVIDER_NAME = "truefoundry"

REQUESTY_PROVIDER_NAME = "requesty"
REQUESTY_DEFAULT_API_BASE = "https://router.requesty.ai/v1"
# Global and regional routers. The model fetch only sends a key to these hosts.
REQUESTY_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "router.requesty.ai",
        "router.eu.requesty.ai",
        "router.us.requesty.ai",
        "router.ap.requesty.ai",
    }
)

PORTKEY_PROVIDER_NAME = "portkey"
# Which API surface a Portkey provider targets; stored in custom_config.
PORTKEY_API_MODE_CONFIG_KEY = "portkey_api_mode"
PORTKEY_API_MODE_CHAT_COMPLETIONS = "chat_completions"
PORTKEY_API_MODE_RESPONSES = "responses"
PORTKEY_API_MODE_MESSAGES = "messages"
PORTKEY_DEFAULT_API_MODE = PORTKEY_API_MODE_CHAT_COMPLETIONS
PORTKEY_DEFAULT_API_BASE_OPENAI = "https://api.portkey.ai/v1"
PORTKEY_DEFAULT_API_BASE_ANTHROPIC = "https://api.portkey.ai"

PROVIDERS_WITH_SPECIAL_API_KEY_HANDLING: dict[str, str] = {
    LlmProviderNames.LM_STUDIO: LM_STUDIO_API_KEY_CONFIG_KEY,
}

OPENROUTER_PROVIDER_NAME = "openrouter"

ANTHROPIC_PROVIDER_NAME = "anthropic"

AZURE_PROVIDER_NAME = "azure"

# LiteLLM's Azure AI Foundry provider, for custom provider rows. An azure
# row's Claude deployments go to Foundry's Anthropic API instead
# (resolve_serving_provider).
AZURE_AI_PROVIDER_NAME = "azure_ai"


VERTEXAI_PROVIDER_NAME = "vertex_ai"
VERTEX_CREDENTIALS_FILE_KWARG = "vertex_credentials"
VERTEX_CREDENTIALS_FILE_KWARG_ENV_VAR_FORMAT = "CREDENTIALS_FILE"
VERTEX_LOCATION_KWARG = "vertex_location"
VERTEX_PROJECT_KWARG = "vertex_project"

VERTEX_AUTH_METHOD_KWARG = "vertex_auth_method"
VERTEX_AUTH_METHOD_SERVICE_ACCOUNT = "service_account_json"
VERTEX_AUTH_METHOD_WORKLOAD_IDENTITY = "workload_identity"

AWS_REGION_NAME_KWARG = "aws_region_name"
AWS_REGION_NAME_KWARG_ENV_VAR_FORMAT = "AWS_REGION_NAME"
AWS_BEARER_TOKEN_BEDROCK_KWARG_ENV_VAR_FORMAT = "AWS_BEARER_TOKEN_BEDROCK"
AWS_ACCESS_KEY_ID_KWARG = "aws_access_key_id"
AWS_ACCESS_KEY_ID_KWARG_ENV_VAR_FORMAT = "AWS_ACCESS_KEY_ID"
AWS_SECRET_ACCESS_KEY_KWARG = "aws_secret_access_key"
AWS_SECRET_ACCESS_KEY_KWARG_ENV_VAR_FORMAT = "AWS_SECRET_ACCESS_KEY"
AWS_SESSION_TOKEN_KWARG = "aws_session_token"
AWS_SESSION_TOKEN_KWARG_ENV_VAR_FORMAT = "AWS_SESSION_TOKEN"
# Cross-account Bedrock: LiteLLM assumes this role ARN via STS before each call.
AWS_ROLE_NAME_KWARG = "aws_role_name"
AWS_ROLE_NAME_KWARG_ENV_VAR_FORMAT = "AWS_ROLE_NAME"
AWS_EXTERNAL_ID_KWARG = "aws_external_id"
AWS_EXTERNAL_ID_KWARG_ENV_VAR_FORMAT = "AWS_EXTERNAL_ID"

AZURE_AD_TOKEN_KWARG = "azure_ad_token"
AZURE_AD_TOKEN_KWARG_ENV_VAR_FORMAT = "AZURE_AD_TOKEN"
