"""With --workers, uvicorn binds the socket itself and hands it to each process.
A connection without TCP_NODELAY adds about 40 ms to each request on a kept-open
connection, because the response body waits for the client's delayed ACK."""

import http.client
import socket
import threading
from typing import Any

import uvicorn


def test_connections_on_a_shared_socket_have_tcp_nodelay() -> None:
    nodelay: list[int] = []

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:  # noqa: ARG001
        for connection in server.server_state.connections:
            transport = connection.transport
            assert transport is not None
            nodelay.append(
                transport.get_extra_info("socket").getsockopt(
                    socket.IPPROTO_TCP, socket.TCP_NODELAY
                )
            )
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, workers=2, log_config=None, lifespan="off"
    )
    server = uvicorn.Server(config)
    listener = config.bind_socket()
    listener.listen()
    thread = threading.Thread(target=server.run, args=([listener],), daemon=True)
    thread.start()
    try:
        client = http.client.HTTPConnection(*listener.getsockname(), timeout=10)
        client.request("GET", "/")
        assert client.getresponse().status == 204
        client.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()

    assert nodelay == [1]
