from fastapi import APIRouter, Request, Response

from model_server.constants import GPUStatus
from model_server.utils import get_gpu_type

router = APIRouter(prefix="/api")


@router.get("/health")
async def healthcheck(request: Request, ready: bool = False) -> Response:
    """With `ready`, 503 until the startup load of the query model ends. Only a
    readiness probe asks for it, so the load never restarts the container."""
    warm_up = request.app.state.query_model_warm_up
    if ready and warm_up is not None and not warm_up.done():
        return Response(status_code=503)
    return Response(status_code=200)


@router.get("/gpu-status")
async def route_gpu_status() -> dict[str, bool | str]:
    gpu_type = get_gpu_type()
    gpu_available = gpu_type != GPUStatus.NONE
    return {"gpu_available": gpu_available, "type": gpu_type}
