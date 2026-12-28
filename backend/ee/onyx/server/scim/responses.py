from fastapi.responses import JSONResponse

from ee.onyx.server.scim.models import ScimError
from onyx.utils.logger import setup_logger

logger = setup_logger()


class ScimJSONResponse(JSONResponse):
    """JSONResponse with Content-Type: application/scim+json (RFC 7644 §3.1)."""

    media_type = "application/scim+json"


def scim_error_response(status: int, detail: str) -> ScimJSONResponse:
    """Build a SCIM-compliant error response (RFC 7644 §3.12)."""
    logger.warning("SCIM error response: status=%s detail=%s", status, detail)
    body = ScimError(status=str(status), detail=detail)
    return ScimJSONResponse(
        status_code=status,
        content=body.model_dump(exclude_none=True),
    )
