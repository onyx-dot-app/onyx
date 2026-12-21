from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from onyx.server.middleware.security_headers import security_headers_middleware


def test_security_headers_added_to_api_responses() -> None:
    app = FastAPI()
    app.add_middleware(security_headers_middleware)

    @app.get("/ping")
    def ping() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(app)
    resp = client.get("/ping")
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_security_headers_do_not_override_explicit_response_headers() -> None:
    app = FastAPI()
    app.add_middleware(security_headers_middleware)

    @app.get("/custom")
    def custom() -> Response:
        return Response(
            content="ok",
            headers={
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )

    client = TestClient(app)
    resp = client.get("/custom")
    assert resp.status_code == 200
    assert resp.headers.get_list("x-content-type-options") == ["nosniff"]
    assert resp.headers["referrer-policy"] == "no-referrer"
