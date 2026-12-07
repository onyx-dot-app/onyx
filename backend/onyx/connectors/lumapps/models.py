from onyx.connectors.models import ConnectorCheckpoint


class LumAppsCheckpoint(ConnectorCheckpoint):
    cursor: str | None = None
