import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.connectors.gong.connector import GongConnector, GongConnectorCheckpoint
from onyx.connectors.models import ConnectorFailure, Document


def _make_transcript(call_id: str) -> dict[str, Any]:
    return {
        "callId": call_id,
        "transcript": [
            {
                "speakerId": "speaker1",
                "sentences": [{"text": "Hello world"}],
            }
        ],
    }


def _make_call_detail(call_id: str, title: str) -> dict[str, Any]:
    return {
        "metaData": {
            "id": call_id,
            "started": "2026-01-15T10:00:00Z",
            "title": title,
            "purpose": "Test call",
            "url": f"https://app.gong.io/call?id={call_id}",
            "system": "test-system",
        },
        "parties": [
            {
                "speakerId": "speaker1",
                "name": "Alice",
                "emailAddress": "alice@test.com",
            }
        ],
    }


@pytest.fixture
def connector() -> GongConnector:
    connector = GongConnector()
    connector.load_credentials(
        {
            "gong_access_key": "test-key",
            "gong_access_key_secret": "test-secret",
        }
    )
    return connector


class TestGongConnectorCheckpoint:
    def test_build_dummy_checkpoint(self, connector: GongConnector) -> None:
        checkpoint = connector.build_dummy_checkpoint()
        assert checkpoint.has_more is True
        assert checkpoint.workspace_ids is None
        assert checkpoint.workspace_index == 0
        assert checkpoint.cursor is None

    def test_validate_checkpoint_json(self, connector: GongConnector) -> None:
        original = GongConnectorCheckpoint(
            has_more=True,
            workspace_ids=["ws1", None],
            workspace_index=1,
            cursor="abc123",
            pending_transcripts={"call1": _make_transcript("call1")},
            pending_call_details_attempts=2,
            pending_retry_after=1234567890.5,
        )
        json_str = original.model_dump_json()
        restored = connector.validate_checkpoint_json(json_str)
        assert restored == original

    @patch.object(GongConnector, "_throttled_request")
    def test_first_call_resolves_workspaces(
        self,
        mock_request: MagicMock,
        connector: GongConnector,
    ) -> None:
        """First checkpoint call should resolve workspaces and return without fetching."""
        checkpoint = connector.build_dummy_checkpoint()
        generator = connector.load_from_checkpoint(0, time.time(), checkpoint)

        with pytest.raises(StopIteration) as exc_info:
            next(generator)

        new_checkpoint = exc_info.value.value
        assert new_checkpoint.workspace_ids == [None]
        assert new_checkpoint.has_more is True
        assert new_checkpoint.workspace_index == 0

        mock_request.assert_not_called()

    @patch.object(GongConnector, "_throttled_request")
    def test_single_page_no_cursor(
        self,
        mock_request: MagicMock,
        connector: GongConnector,
    ) -> None:
        """Single page of transcripts with no pagination cursor."""
        transcript_response = MagicMock()
        transcript_response.status_code = 200
        transcript_response.json.return_value = {
            "callTranscripts": [_make_transcript("call1")],
            "records": {},
        }

        details_response = MagicMock()
        details_response.status_code = 200
        details_response.json.return_value = {
            "calls": [_make_call_detail("call1", "Test Call")]
        }

        mock_request.side_effect = [transcript_response, details_response]

        checkpoint = GongConnectorCheckpoint(
            has_more=True,
            workspace_ids=[None],
            workspace_index=0,
        )

        docs: list[Document] = []
        failures: list[ConnectorFailure] = []
        generator = connector.load_from_checkpoint(0, time.time(), checkpoint)
        try:
            while True:
                item = next(generator)
                if isinstance(item, Document):
                    docs.append(item)
                elif isinstance(item, ConnectorFailure):
                    failures.append(item)
        except StopIteration as e:
            checkpoint = e.value

        assert len(docs) == 1
        assert docs[0].semantic_identifier == "Test Call"
        assert len(failures) == 0
        assert checkpoint.has_more is False
        assert checkpoint.workspace_index == 1

    @patch.object(GongConnector, "_throttled_request")
    def test_multi_page_with_cursor(
        self,
        mock_request: MagicMock,
        connector: GongConnector,
    ) -> None:
        """Two pages of transcripts — cursor advances between checkpoint calls."""
        page1_response = MagicMock()
        page1_response.status_code = 200
        page1_response.json.return_value = {
            "callTranscripts": [_make_transcript("call1")],
            "records": {"cursor": "page2cursor"},
        }

        details1_response = MagicMock()
        details1_response.status_code = 200
        details1_response.json.return_value = {
            "calls": [_make_call_detail("call1", "Call One")]
        }

        page2_response = MagicMock()
        page2_response.status_code = 200
        page2_response.json.return_value = {
            "callTranscripts": [_make_transcript("call2")],
            "records": {},
        }

        details2_response = MagicMock()
        details2_response.status_code = 200
        details2_response.json.return_value = {
            "calls": [_make_call_detail("call2", "Call Two")]
        }

        mock_request.side_effect = [
            page1_response,
            details1_response,
            page2_response,
            details2_response,
        ]

        checkpoint = GongConnectorCheckpoint(
            has_more=True,
            workspace_ids=[None],
            workspace_index=0,
        )

        all_docs: list[Document] = []

        # First checkpoint call — page 1
        generator = connector.load_from_checkpoint(0, time.time(), checkpoint)
        try:
            while True:
                item = next(generator)
                if isinstance(item, Document):
                    all_docs.append(item)
        except StopIteration as e:
            checkpoint = e.value

        assert len(all_docs) == 1
        assert checkpoint.cursor == "page2cursor"
        assert checkpoint.has_more is True

        generator = connector.load_from_checkpoint(0, time.time(), checkpoint)
        try:
            while True:
                item = next(generator)
                if isinstance(item, Document):
                    all_docs.append(item)
        except StopIteration as e:
            checkpoint = e.value

        assert len(all_docs) == 2
        assert all_docs[0].semantic_identifier == "Call One"
        assert all_docs[1].semantic_identifier == "Call Two"
        assert checkpoint.has_more is False

    @patch.object(GongConnector, "_throttled_request")
    def test_missing_call_details_yields_failure(
        self,
        mock_request: MagicMock,
        connector: GongConnector,
    ) -> None:
        """Missing call details persist across checkpoint invocations and
        eventually yield ConnectorFailure once MAX_CALL_DETAILS_ATTEMPTS is hit.
        No in-call sleep — retries happen on subsequent invocations, gated by
        the wall-clock retry-after deadline on the checkpoint.
        """
        transcript_response = MagicMock()
        transcript_response.status_code = 200
        transcript_response.json.return_value = {
            "callTranscripts": [_make_transcript("call1")],
            "records": {},
        }

        # Return empty call details every time (simulating the race condition)
        empty_details = MagicMock()
        empty_details.status_code = 200
        empty_details.json.return_value = {"calls": []}

        mock_request.side_effect = [transcript_response] + [
            empty_details
        ] * GongConnector.MAX_CALL_DETAILS_ATTEMPTS

        checkpoint = GongConnectorCheckpoint(
            has_more=True,
            workspace_ids=[None],
            workspace_index=0,
        )

        failures: list[ConnectorFailure] = []
        docs: list[Document] = []

        # Jump the clock past any retry deadline on each invocation so we
        # exercise the retry path without real sleeping. The test for the
        # backoff-gate itself lives in test_backoff_gate_prevents_retry_too_soon.
        fake_now = [1_000_000.0]

        def _advance_clock() -> float:
            fake_now[0] += 10_000.0
            return fake_now[0]

        invocation_cap = GongConnector.MAX_CALL_DETAILS_ATTEMPTS + 5
        with patch(
            "onyx.connectors.gong.connector.time.time", side_effect=_advance_clock
        ):
            for _ in range(invocation_cap):
                if not checkpoint.has_more:
                    break
                generator = connector.load_from_checkpoint(0, fake_now[0], checkpoint)
                try:
                    while True:
                        item = next(generator)
                        if isinstance(item, ConnectorFailure):
                            failures.append(item)
                        elif isinstance(item, Document):
                            docs.append(item)
                except StopIteration as e:
                    checkpoint = e.value

        assert len(docs) == 0
        assert len(failures) == 1
        assert failures[0].failed_document is not None
        assert failures[0].failed_document.document_id == "call1"
        assert checkpoint.has_more is False
        assert checkpoint.pending_transcripts == {}
        assert checkpoint.pending_call_details_attempts == 0
        assert checkpoint.pending_retry_after is None
        assert mock_request.call_count == 1 + GongConnector.MAX_CALL_DETAILS_ATTEMPTS

    @patch.object(GongConnector, "_throttled_request")
    def test_multi_workspace_iteration(
        self,
        mock_request: MagicMock,
        connector: GongConnector,
    ) -> None:
        """Checkpoint iterates through multiple workspaces."""
        ws1_transcript = MagicMock()
        ws1_transcript.status_code = 200
        ws1_transcript.json.return_value = {
            "callTranscripts": [_make_transcript("call_ws1")],
            "records": {},
        }
        ws1_details = MagicMock()
        ws1_details.status_code = 200
        ws1_details.json.return_value = {
            "calls": [_make_call_detail("call_ws1", "WS1 Call")]
        }

        ws2_transcript = MagicMock()
        ws2_transcript.status_code = 200
        ws2_transcript.json.return_value = {
            "callTranscripts": [_make_transcript("call_ws2")],
            "records": {},
        }
        ws2_details = MagicMock()
        ws2_details.status_code = 200
        ws2_details.json.return_value = {
            "calls": [_make_call_detail("call_ws2", "WS2 Call")]
        }

        mock_request.side_effect = [
            ws1_transcript,
            ws1_details,
            ws2_transcript,
            ws2_details,
        ]

        checkpoint = GongConnectorCheckpoint(
            has_more=True,
            workspace_ids=["ws1_id", "ws2_id"],
            workspace_index=0,
        )

        all_docs: list[Document] = []

        generator = connector.load_from_checkpoint(0, time.time(), checkpoint)
        try:
            while True:
                item = next(generator)
                if isinstance(item, Document):
                    all_docs.append(item)
        except StopIteration as e:
            checkpoint = e.value

        assert checkpoint.workspace_index == 1
        assert checkpoint.has_more is True

        generator = connector.load_from_checkpoint(0, time.time(), checkpoint)
        try:
            while True:
                item = next(generator)
                if isinstance(item, Document):
                    all_docs.append(item)
        except StopIteration as e:
            checkpoint = e.value

        assert len(all_docs) == 2
        assert all_docs[0].semantic_identifier == "WS1 Call"
        assert all_docs[1].semantic_identifier == "WS2 Call"
        assert checkpoint.has_more is False
        assert checkpoint.workspace_index == 2

    @patch.object(GongConnector, "_throttled_request")
    def test_empty_workspace_404(
        self,
        mock_request: MagicMock,
        connector: GongConnector,
    ) -> None:
        """404 from transcript API means no calls — workspace exhausted."""
        response_404 = MagicMock()
        response_404.status_code = 404

        mock_request.return_value = response_404

        checkpoint = GongConnectorCheckpoint(
            has_more=True,
            workspace_ids=[None],
            workspace_index=0,
        )

        generator = connector.load_from_checkpoint(0, time.time(), checkpoint)
        try:
            while True:
                next(generator)
        except StopIteration as e:
            checkpoint = e.value

        assert checkpoint.has_more is False
        assert checkpoint.workspace_index == 1

    @patch.object(GongConnector, "_throttled_request")
    def test_partial_details_defers_and_resolves_next_invocation(
        self,
        mock_request: MagicMock,
        connector: GongConnector,
    ) -> None:
        """A transcript whose call details are missing gets stashed into
        pending_transcripts and resolves on a later checkpoint invocation.
        Resolved docs are yielded in the order they become available."""
        transcript_response = MagicMock()
        transcript_response.status_code = 200
        transcript_response.json.return_value = {
            "callTranscripts": [
                _make_transcript("call1"),
                _make_transcript("call2"),
            ],
            "records": {},
        }

        # First fetch: returns call1 but not call2
        partial_details = MagicMock()
        partial_details.status_code = 200
        partial_details.json.return_value = {
            "calls": [_make_call_detail("call1", "Call One")]
        }

        missing_details = MagicMock()
        missing_details.status_code = 200
        missing_details.json.return_value = {
            "calls": [_make_call_detail("call2", "Call Two")]
        }

        mock_request.side_effect = [
            transcript_response,
            partial_details,
            missing_details,
        ]

        checkpoint = GongConnectorCheckpoint(
            has_more=True,
            workspace_ids=[None],
            workspace_index=0,
        )

        docs: list[Document] = []

        fake_now = [1_000_000.0]

        def _advance_clock() -> float:
            fake_now[0] += 10_000.0
            return fake_now[0]

        with patch(
            "onyx.connectors.gong.connector.time.time", side_effect=_advance_clock
        ):
            generator = connector.load_from_checkpoint(0, fake_now[0], checkpoint)
            try:
                while True:
                    item = next(generator)
                    if isinstance(item, Document):
                        docs.append(item)
            except StopIteration as e:
                checkpoint = e.value

            assert len(docs) == 1
            assert docs[0].semantic_identifier == "Call One"
            assert "call2" in checkpoint.pending_transcripts
            assert checkpoint.pending_call_details_attempts == 1
            assert checkpoint.pending_retry_after is not None
            assert checkpoint.has_more is True

            # Invocation 2: retries missing (only call2), yields it, clears pending
            generator = connector.load_from_checkpoint(0, fake_now[0], checkpoint)
            try:
                while True:
                    item = next(generator)
                    if isinstance(item, Document):
                        docs.append(item)
            except StopIteration as e:
                checkpoint = e.value

        assert len(docs) == 2
        assert docs[1].semantic_identifier == "Call Two"
        assert checkpoint.pending_transcripts == {}
        assert checkpoint.pending_call_details_attempts == 0
        assert checkpoint.pending_retry_after is None

        # Verify: 3 API calls total (1 transcript + 1 full details + 1 retry for missing only)
        assert mock_request.call_count == 3
        # The retry call should only request call2, not both
        retry_call_body = mock_request.call_args_list[2][1]["json"]
        assert retry_call_body["filter"]["callIds"] == ["call2"]

    @patch.object(GongConnector, "_throttled_request")
    def test_backoff_gate_prevents_retry_too_soon(
        self,
        mock_request: MagicMock,
        connector: GongConnector,
    ) -> None:
        """If the retry-after deadline hasn't elapsed, _resolve_pending must
        NOT issue a /v2/calls/extensive request. Prevents burning through
        MAX_CALL_DETAILS_ATTEMPTS when workers re-invoke tightly.
        """
        pending_transcript = _make_transcript("call1")
        fixed_now = 1_000_000.0
        retry_after = fixed_now + 30

        checkpoint = GongConnectorCheckpoint(
            has_more=True,
            workspace_ids=[None],
            workspace_index=0,
            pending_transcripts={"call1": pending_transcript},
            pending_call_details_attempts=1,
            pending_retry_after=retry_after,
        )

        with patch("onyx.connectors.gong.connector.time.time", return_value=fixed_now):
            generator = connector.load_from_checkpoint(0, fixed_now, checkpoint)
            try:
                while True:
                    next(generator)
            except StopIteration as e:
                checkpoint = e.value

        mock_request.assert_not_called()
        # Pending state preserved for later retry
        assert "call1" in checkpoint.pending_transcripts
        assert checkpoint.pending_call_details_attempts == 1
        assert checkpoint.pending_retry_after == retry_after
        assert checkpoint.has_more is True

    @patch.object(GongConnector, "_throttled_request")
    def test_pending_retry_does_not_block_on_time_sleep(
        self,
        mock_request: MagicMock,
        connector: GongConnector,
    ) -> None:
        """Pending-transcript retry must never call time.sleep() with a
        non-trivial delay — spacing between retries is enforced via the
        wall-clock retry-after deadline stored on the checkpoint, not by
        blocking inside load_from_checkpoint.
        """
        transcript_response = MagicMock()
        transcript_response.status_code = 200
        transcript_response.json.return_value = {
            "callTranscripts": [_make_transcript("call1")],
            "records": {},
        }
        empty_details = MagicMock()
        empty_details.status_code = 200
        empty_details.json.return_value = {"calls": []}

        mock_request.side_effect = [transcript_response] + [
            empty_details
        ] * GongConnector.MAX_CALL_DETAILS_ATTEMPTS

        checkpoint = GongConnectorCheckpoint(
            has_more=True,
            workspace_ids=[None],
            workspace_index=0,
        )

        fake_now = [1_000_000.0]

        def _advance_clock() -> float:
            fake_now[0] += 10_000.0
            return fake_now[0]

        with (
            patch("onyx.connectors.gong.connector.time.sleep") as mock_sleep,
            patch(
                "onyx.connectors.gong.connector.time.time", side_effect=_advance_clock
            ),
        ):
            invocation_cap = GongConnector.MAX_CALL_DETAILS_ATTEMPTS + 5
            for _ in range(invocation_cap):
                if not checkpoint.has_more:
                    break
                generator = connector.load_from_checkpoint(0, fake_now[0], checkpoint)
                try:
                    while True:
                        next(generator)
                except StopIteration as e:
                    checkpoint = e.value

            # The only legitimate sleep is the sub-second throttle in
            # _throttled_request (<= MIN_REQUEST_INTERVAL). Assert we never
            # sleep for anything close to the per-retry backoff delays.
            for call in mock_sleep.call_args_list:
                delay_arg = call.args[0] if call.args else 0
                assert delay_arg <= GongConnector.MIN_REQUEST_INTERVAL

    @patch.object(GongConnector, "_throttled_request")
    def test_expired_cursor_restarts_workspace(
        self,
        mock_request: MagicMock,
        connector: GongConnector,
    ) -> None:
        """Expired pagination cursor resets checkpoint to restart the workspace."""
        expired_response = MagicMock()
        expired_response.status_code = 400
        expired_response.ok = False
        expired_response.text = '{"requestId":"abc","errors":["cursor has expired"]}'

        mock_request.return_value = expired_response

        checkpoint = GongConnectorCheckpoint(
            has_more=True,
            workspace_ids=[None],
            workspace_index=0,
            cursor="stale-cursor",
        )

        docs: list[Document] = []
        generator = connector.load_from_checkpoint(0, time.time(), checkpoint)
        try:
            while True:
                item = next(generator)
                if isinstance(item, Document):
                    docs.append(item)
        except StopIteration as e:
            checkpoint = e.value

        assert len(docs) == 0
        # Cursor reset so next call restarts the workspace from scratch
        assert checkpoint.cursor is None
        assert checkpoint.workspace_index == 0
        assert checkpoint.has_more is True


_GONG_CREDS = {"gong_access_key": "key", "gong_access_key_secret": "secret"}


def test_default_base_url_when_not_overridden() -> None:
    connector = GongConnector()
    connector.load_credentials(_GONG_CREDS)
    assert connector.base_url == "https://api.gong.io"
    assert connector.make_url("/v2/workspaces") == "https://api.gong.io/v2/workspaces"


def test_base_url_override_normalizes_scheme_and_trailing_slash() -> None:
    connector = GongConnector()
    connector.load_credentials(
        {**_GONG_CREDS, "gong_base_url": "eu-99999.api.gong.io/"}
    )
    assert connector.base_url == "https://eu-99999.api.gong.io"
    assert (
        connector.make_url("/v2/calls/transcript")
        == "https://eu-99999.api.gong.io/v2/calls/transcript"
    )


def test_empty_base_url_falls_back_to_default() -> None:
    connector = GongConnector()
    connector.load_credentials({**_GONG_CREDS, "gong_base_url": ""})
    assert connector.base_url == "https://api.gong.io"


def test_base_url_rejects_non_gong_host() -> None:
    connector = GongConnector()
    with pytest.raises(ValueError):
        connector.load_credentials(
            {**_GONG_CREDS, "gong_base_url": "https://attacker.example.com"}
        )


def test_base_url_rejects_host_spoofing_gong_suffix() -> None:
    connector = GongConnector()
    with pytest.raises(ValueError):
        connector.load_credentials(
            {**_GONG_CREDS, "gong_base_url": "https://api.gong.io.attacker.com"}
        )


@pytest.mark.parametrize("scheme", ["http", "HTTP", "HtTp"])
def test_base_url_rejects_http_scheme(scheme: str) -> None:
    connector = GongConnector()
    with pytest.raises(ValueError, match="must use https"):
        connector.load_credentials(
            {**_GONG_CREDS, "gong_base_url": f"{scheme}://eu-99999.api.gong.io"}
        )


def test_compute_time_range_clamps_inverted_start_to_end() -> None:
    from datetime import datetime, timezone

    end = datetime(2026, 9, 25, 4, 12, tzinfo=timezone.utc).timestamp()
    start = datetime(2026, 11, 15, 20, 21, tzinfo=timezone.utc).timestamp()

    start_iso, end_iso = GongConnector._compute_time_range(start, end)

    assert datetime.fromisoformat(start_iso) < datetime.fromisoformat(end_iso)


@patch.object(GongConnector, "_throttled_request")
def test_fetch_transcript_page_includes_response_body_on_http_error(
    mock_request: MagicMock,
    connector: GongConnector,
) -> None:
    import requests

    bad_response = MagicMock()
    bad_response.status_code = 400
    bad_response.ok = False
    bad_response.text = '{"requestId":"req-123","errors":["filter.fromDateTime: must be before toDateTime"]}'
    bad_response.raise_for_status.side_effect = requests.HTTPError(
        "400 Client Error: Bad Request for url: https://api.gong.io/v2/calls/transcript",
        response=bad_response,
    )
    mock_request.return_value = bad_response

    with pytest.raises(requests.HTTPError, match="req-123") as exc_info:
        connector._fetch_transcript_page(
            "2026-11-15T00:00:00Z", "2026-09-25T00:00:00Z", None, None
        )

    assert "must be before toDateTime" in str(exc_info.value)
    assert exc_info.value.response is bad_response
