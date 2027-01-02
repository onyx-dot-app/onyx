SLACK_BOT_PERSONA_PREFIX = "__slack_bot_persona__"
DEFAULT_PERSONA_SLACK_CHANNEL_NAME = "DEFAULT_SLACK_CHANNEL"

CONNECTOR_VALIDATION_ERROR_MESSAGE_PREFIX = "ConnectorValidationError:"
SERVICE_OUTAGE_ERROR_MESSAGE_PREFIX = "A service that indexing needs was away:"


class UnsetType:
    def __repr__(self) -> str:
        return "<UNSET>"


UNSET = UnsetType()
