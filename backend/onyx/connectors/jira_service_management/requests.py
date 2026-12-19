from collections.abc import Callable, Iterator
from typing import Any

FetchPage = Callable[[str, dict[str, int | str]], dict[str, Any]]


class ServiceDeskRequests:
    def __init__(self, fetch: FetchPage, project_key: str) -> None:
        self._fetch = fetch
        self._project_key = project_key.strip().upper()

    def _values(self, path: str, **filters: str) -> Iterator[dict[str, Any]]:
        start = 0
        while True:
            page = self._fetch(path, {"start": start, "limit": 50, **filters})
            values = page["values"]
            if page.get("start", start) != start or not isinstance(values, list):
                raise ValueError(f"Invalid service desk page at offset {start}")
            yield from values
            if page["isLastPage"]:
                return
            if not values:
                raise ValueError("Empty non-final service desk page")
            start += len(values)

    def _desk_id(self) -> str:
        for desk in self._values("servicedesk"):
            if desk["projectKey"].upper() == self._project_key:
                return str(desk["id"])
        raise ValueError(f"No accessible service desk for project {self._project_key}")

    def tickets(self) -> Iterator[dict[str, Any]]:
        desk_id = self._desk_id()
        for ticket in self._values(
            "request",
            serviceDeskId=desk_id,
            requestStatus="ALL_REQUESTS",
            requestOwnership="ALL_REQUESTS",
        ):
            if str(ticket["serviceDeskId"]) != desk_id:
                raise ValueError("Request belongs to a different service desk")
            yield ticket

    def public_comments(self, issue_id: str) -> Iterator[dict[str, Any]]:
        if not issue_id.isdecimal():
            raise ValueError("Invalid service request issue ID")
        for comment in self._values(
            f"request/{issue_id}/comment", public="true", internal="false"
        ):
            if comment.get("public") is True:
                yield comment
