SCIM_PREFIX = "/scim/v2"

SERVICE_PROVIDER_CONFIG_PATH = "/ServiceProviderConfig"
RESOURCE_TYPES_PATH = "/ResourceTypes"
SCHEMAS_PATH = "/Schemas"

# Identity providers read these static documents before configuring a token.
SCIM_DISCOVERY_PATHS = (
    SCIM_PREFIX + SERVICE_PROVIDER_CONFIG_PATH,
    SCIM_PREFIX + RESOURCE_TYPES_PATH,
    SCIM_PREFIX + SCHEMAS_PATH,
)
