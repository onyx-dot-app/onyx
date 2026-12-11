import json

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from scripts.prompt_visualizer.app import app
from scripts.prompt_visualizer.research import FINDINGS, QUESTION, TASK


@pytest.mark.parametrize(
    ("stage", "expected_tools", "choice"),
    [
        (0, {"generate_plan"}, "auto"),
        (1, set(), None),
        (2, {"research_agent", "generate_report"}, "required"),
        (
            3,
            {"web_search", "open_url", "internal_search", "generate_report"},
            "required",
        ),
        (4, set(), None),
    ],
)
def test_research_route_offers_each_agents_phase_tools(
    stage: int, expected_tools: set[str], choice: str | None
) -> None:
    response = TestClient(app).get("/", params={"harness": "research", "stage": stage})
    response.raise_for_status()
    raw = BeautifulSoup(response.text, "html.parser").select_one("#request-json")
    assert raw is not None
    request = json.loads(raw.get_text())
    assert {
        tool["function"]["name"] for tool in request.get("tools", [])
    } == expected_tools
    assert request.get("tool_choice") == choice
    contents = [
        message["content"] for message in request["messages"] if "content" in message
    ]
    assert (QUESTION in contents) == (stage != 3)
    assert (TASK in contents) == (stage == 3)
    assert (FINDINGS in contents) == (stage == 4)
