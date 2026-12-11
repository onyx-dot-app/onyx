"""Mock control plane for the playground integration tests.

Answers only the calls the data plane makes to the control plane on the
playground: the sign-up check and each tenant's usage limit state. Every call
must carry the data plane's signed token. Tests set a tenant's state through a
test-only route."""

import threading
from collections.abc import Awaitable, Callable
from datetime import datetime

import jwt
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from onyx.configs.app_configs import DATA_PLANE_SECRET, JWT_ALGORITHM


class TenantState(BaseModel):
    """What the mock answers for one tenant. A ``status`` other than 200 is
    sent instead of the state, as a control plane that is failing."""

    trial_start: datetime | None = None
    limits: dict[str, int] = {}
    status: int = 200


class StateRead(BaseModel):
    """One read of a tenant's state, as the mock answered it."""

    tenant_id: str
    status: int


def _signed_by_data_plane(request: Request) -> bool:
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return False
    try:
        payload = jwt.decode(
            auth_header.removeprefix("Bearer "),
            DATA_PLANE_SECRET,
            algorithms=[JWT_ALGORITHM],
        )
    except jwt.InvalidTokenError:
        return False
    return payload.get("iss") == "data_plane" and payload.get("scope") == "api_access"


def create_app() -> FastAPI:
    app = FastAPI()
    lock = threading.Lock()
    tenants: dict[str, TenantState] = {}
    reads: list[StateRead] = []

    @app.middleware("http")
    async def require_data_plane_token(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if not request.url.path.startswith("/test/") and not _signed_by_data_plane(
            request
        ):
            return JSONResponse({"detail": "Invalid token"}, status_code=401)
        return await call_next(request)

    @app.post("/sign-up-domain")
    def sign_up_domain() -> dict[str, str]:
        # Every test tenant is a new team.
        return {"state": "new"}

    @app.get("/tenants/{tenant_id}/usage-limit-overrides")
    def usage_limit_overrides(tenant_id: str) -> JSONResponse:
        with lock:
            state = tenants.get(tenant_id)
            status = state.status if state else 404
            reads.append(StateRead(tenant_id=tenant_id, status=status))
        if state is None or status != 200:
            return JSONResponse({"detail": "Unavailable"}, status_code=status)
        return JSONResponse(
            {
                "trial_start": (
                    state.trial_start.isoformat() if state.trial_start else None
                ),
                "limits": state.limits,
            }
        )

    @app.put("/test/tenants/{tenant_id}")
    def set_tenant(tenant_id: str, state: TenantState) -> None:
        with lock:
            tenants[tenant_id] = state

    @app.get("/test/tenants/{tenant_id}/reads")
    def tenant_reads(tenant_id: str) -> list[StateRead]:
        with lock:
            return [read for read in reads if read.tenant_id == tenant_id]

    return app
