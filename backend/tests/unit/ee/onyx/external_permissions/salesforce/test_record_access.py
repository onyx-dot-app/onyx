"""Record access covers every requested record, past the 200-ID query limit."""

import re
from typing import Any
from unittest.mock import MagicMock

from ee.onyx.external_permissions.salesforce.utils import (
    get_objects_access_for_user_id,
)

_RECORD_ID = re.compile(r"'(001\w+)'")


def _client() -> MagicMock:
    def query_all(query: str) -> dict[str, Any]:
        ids = _RECORD_ID.findall(query)
        return {"records": [{"RecordId": id_, "HasReadAccess": True} for id_ in ids]}

    client = MagicMock()
    client.query_all.side_effect = query_all
    return client


def test_access_covers_more_than_200_records() -> None:
    client = _client()
    record_ids = [f"001{i:012d}" for i in range(450)]

    access = get_objects_access_for_user_id(client, "005USER", record_ids)

    assert access == dict.fromkeys(record_ids, True)
    # Each SOQL query stays within the Salesforce limit.
    assert client.query_all.call_count == 3
    assert all(
        len(_RECORD_ID.findall(call.args[0])) <= 200
        for call in client.query_all.call_args_list
    )


def test_no_records_makes_no_query() -> None:
    client = _client()

    assert get_objects_access_for_user_id(client, "005USER", []) == {}
    client.query_all.assert_not_called()
