"""Follow a prompt branch through the browser and the real local preview server."""

import socket
from collections.abc import Iterator
from threading import Thread

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright
from scripts.prompt_visualizer.app import app


@pytest.fixture(scope="module")
def visualizer_url() -> Iterator[str]:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def test_setting_updates_open_transcript(visualizer_url: str) -> None:
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        page = browser.new_page(viewport={"width": 1360, "height": 800})
        page.goto(visualizer_url)
        page.get_by_role("button", name="Final model input").click()
        system = page.locator('#messages details[data-role="system"]').first
        if system.get_attribute("open") is None:
            system.locator("summary").click()
        expect(system).to_have_attribute("open", "")
        expect(system).not_to_contain_text("Example Labs")
        page.get_by_role("switch", name="Company context").click()
        expect(system).to_have_attribute("open", "")
        expect(system).to_contain_text("Example Labs")
