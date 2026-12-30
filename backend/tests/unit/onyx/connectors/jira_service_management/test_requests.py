from unittest import TestCase
from unittest.mock import Mock, call

from onyx.connectors.jira_service_management.requests import ServiceDeskRequests


def _desk() -> dict:
    return {"values": [{"id": "2", "projectKey": "HELP"}], "isLastPage": True}


class TestServiceDeskRequests(TestCase):
    def test_scoped_listing_with_server_page_cap(self) -> None:
        first = {"serviceDeskId": "2", "issueKey": "HELP-9"}
        second = {"serviceDeskId": "2", "issueKey": "HELP-1"}
        other = {"id": "1", "projectKey": "OTHER"}
        fetch = Mock(
            side_effect=[
                {"values": [other], "isLastPage": False},
                _desk(),
                {"values": [first], "isLastPage": False},
                {"values": [second], "isLastPage": True},
            ]
        )
        requests = ServiceDeskRequests(fetch, "help")
        self.assertEqual(list(requests.tickets()), [first, second])
        filters = {
            "serviceDeskId": "2",
            "requestStatus": "ALL_REQUESTS",
            "requestOwnership": "ALL_REQUESTS",
        }
        self.assertEqual(
            fetch.call_args_list,
            [
                call("servicedesk", {"start": 0, "limit": 50}),
                call("servicedesk", {"start": 1, "limit": 50}),
                call("request", {"start": 0, "limit": 50, **filters}),
                call("request", {"start": 1, "limit": 50, **filters}),
            ],
        )

    def test_unknown_project_never_lists_requests(self) -> None:
        fetch = Mock(return_value=_desk())
        with self.assertRaisesRegex(ValueError, "No accessible service desk"):
            list(ServiceDeskRequests(fetch, "OTHER").tickets())
        self.assertEqual(fetch.call_count, 1)

    def test_wrong_desk_fails_closed(self) -> None:
        page = {"values": [{"serviceDeskId": "1"}], "isLastPage": True}
        with self.assertRaisesRegex(ValueError, "different service desk"):
            fetch = Mock(side_effect=[_desk(), page])
            list(ServiceDeskRequests(fetch, "HELP").tickets())

    def test_empty_nonfinal_page_is_not_success(self) -> None:
        fetch = Mock(return_value={"values": [], "isLastPage": False})
        with self.assertRaisesRegex(ValueError, "Empty non-final"):
            list(ServiceDeskRequests(fetch, "HELP").tickets())

    def test_paginated_comments_exclude_internal_and_unknown_visibility(self) -> None:
        first = {"public": True, "body": "Public"}
        last = {"public": True, "body": "Later"}
        internal = {"public": False, "body": "Private"}
        fetch = Mock(
            side_effect=[
                {"values": [first, internal, {}], "isLastPage": False},
                {"values": [last], "isLastPage": True},
            ]
        )
        requests = ServiceDeskRequests(fetch, "HELP")
        self.assertEqual(list(requests.public_comments("123")), [first, last])
        fetch.assert_called_with(
            "request/123/comment",
            {"start": 3, "limit": 50, "public": "true", "internal": "false"},
        )
