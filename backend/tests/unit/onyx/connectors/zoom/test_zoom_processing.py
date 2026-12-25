from unittest.mock import MagicMock

import pytest
import requests

from onyx.connectors.exceptions import (
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.models import ConnectorFailure, Document
from onyx.connectors.zoom.recordings.models import OccurrenceWork, ZoomSessionType
from onyx.connectors.zoom.recordings.processing import (
    parse_zoom_document_id,
    process_occurrence,
    zoom_document_id,
)
from tests.unit.onyx.connectors.zoom.helpers import (
    http_error,
    occurrence_work,
    with_transcript,
)
from tests.unit.onyx.connectors.zoom.zoom_api_shapes import (
    past_meeting_details,
    recording_entry,
    recording_with_transcript,
)


def _client_with_transcript() -> MagicMock:
    client = with_transcript()
    client.get_past_meeting_details.return_value = past_meeting_details(
        topic="Weekly Sync"
    )
    return client


def _run(
    client: MagicMock,
    work: OccurrenceWork,
) -> list[Document | ConnectorFailure]:
    """Leaves the access list off: these tests are about transcripts, and
    access lists have their own file. process_occurrence answers with at most
    one item; the tests read it as a list so an unexpected extra one would show
    up as a length mismatch."""
    processed = process_occurrence(client, work, resolve_access=None)
    return [] if processed is None else [processed]


class TestZoomDocumentId:
    """A targeted reindex is handed document ids and nothing else, so the id
    has to say which session type it came from. Changing this scheme after
    documents exist orphans them, so these values are effectively frozen."""

    def test_meeting_and_webinar_ids_are_distinguishable(self) -> None:
        meeting = zoom_document_id(ZoomSessionType.MEETING, "abc==")
        webinar = zoom_document_id(ZoomSessionType.WEBINAR, "abc==")

        assert meeting == "ZOOM_MEETING_abc=="
        assert webinar == "ZOOM_WEBINAR_abc=="
        assert meeting != webinar

    @pytest.mark.parametrize("session_type", list(ZoomSessionType))
    @pytest.mark.parametrize(
        "occurrence_uuid",
        # Zoom uuids are base64, so an underscore, a slash and padding all
        # turn up in real ones.
        ["uuid-abc", "xy_z==", "4444AAAiAAAAAiAiAiiAii==", "a/b+c_d=="],
    )
    def test_an_id_round_trips(
        self, session_type: ZoomSessionType, occurrence_uuid: str
    ) -> None:
        document_id = zoom_document_id(session_type, occurrence_uuid)

        assert parse_zoom_document_id(document_id) == (session_type, occurrence_uuid)

    @pytest.mark.parametrize(
        "document_id",
        [
            "",
            "ZOOM",
            "ZOOM_MEETING",
            "ZOOM_MEETING_",
            "SLACK_MEETING_uuid-abc",
            "ZOOM_BREAKOUT_uuid-abc",
            "zoom_meeting_uuid-abc",
        ],
    )
    def test_an_id_this_connector_never_wrote_is_rejected(
        self, document_id: str
    ) -> None:
        assert parse_zoom_document_id(document_id) is None


class TestProcessOccurrence:
    def test_recorded_occurrence_becomes_document(self) -> None:
        client = _client_with_transcript()

        items = _run(client, occurrence_work())

        assert len(items) == 1
        doc = items[0]
        assert isinstance(doc, Document)
        assert doc.id == "ZOOM_MEETING_uuid-abc"
        assert doc.semantic_identifier == "Weekly Sync"
        assert doc.metadata == {"session_type": "meeting"}
        assert doc.sections[0].text is not None
        assert "Jane Doe: Hello everyone" in doc.sections[0].text
        assert doc.doc_created_at is not None
        client.get_recording.assert_called_once_with("uuid-abc")
        client.get_past_meeting_details.assert_called_once_with("uuid-abc")

    def test_reserved_cue_identifier_preserves_indexed_speech(self) -> None:
        client = _client_with_transcript()
        client.download_transcript_vtt.return_value = (
            "WEBVTT\n\n"
            "NOTE generated transcript\n\n"
            "STYLE\n00:00:01.000 --> 00:00:02.000\nJane: Important decision\n"
        )

        items = _run(client, occurrence_work())

        assert len(items) == 1
        doc = items[0]
        assert isinstance(doc, Document)
        assert doc.sections[0].text == "Jane: Important decision"

    def test_never_recorded_is_skipped(self) -> None:
        client = _client_with_transcript()
        client.get_recording.side_effect = http_error(404)

        assert _run(client, occurrence_work()) == []
        client.download_transcript_vtt.assert_not_called()

    def test_a_recording_without_a_transcript_is_skipped(self) -> None:
        client = _client_with_transcript()
        client.get_recording.return_value = recording_entry(recording_files=[])

        assert _run(client, occurrence_work()) == []
        client.download_transcript_vtt.assert_not_called()

    def test_not_ready_transcript_is_skipped(self) -> None:
        client = _client_with_transcript()
        client.get_recording.return_value = recording_with_transcript(
            download_url=None, is_ready=False
        )

        assert _run(client, occurrence_work()) == []
        client.download_transcript_vtt.assert_not_called()

    def test_a_transcript_still_processing_is_skipped_even_with_a_url(self) -> None:
        # Zoom fills in the download URL before the file is finished.
        client = _client_with_transcript()
        client.get_recording.return_value = recording_with_transcript(
            download_url="https://zoom.example/t.vtt",
            is_ready=False,
        )

        assert _run(client, occurrence_work()) == []
        client.download_transcript_vtt.assert_not_called()

    def test_a_ready_transcript_downloads(self) -> None:
        client = _client_with_transcript()
        client.get_recording.return_value = recording_with_transcript(
            download_url="https://zoom.example/t.vtt"
        )

        items = _run(client, occurrence_work())

        # A ConnectorFailure is also one item, so the type has to be asserted.
        assert len(items) == 1
        assert isinstance(items[0], Document)
        client.download_transcript_vtt.assert_called_once_with(
            "https://zoom.example/t.vtt"
        )

    def test_missing_download_url_is_skipped(self) -> None:
        client = _client_with_transcript()
        client.get_recording.return_value = recording_with_transcript(download_url=None)

        assert _run(client, occurrence_work()) == []
        client.download_transcript_vtt.assert_not_called()

    def test_transcript_fetch_failure_yields_document_failure(self) -> None:
        client = _client_with_transcript()
        client.get_recording.side_effect = RuntimeError("boom")

        items = _run(client, occurrence_work())

        assert len(items) == 1
        failure = items[0]
        assert isinstance(failure, ConnectorFailure)
        assert failure.failed_document is not None
        assert failure.failed_document.document_id == "ZOOM_MEETING_uuid-abc"
        # The runner only reports a failure to Sentry when this is set.
        assert failure.exception is not None

    def test_transcript_download_failure_yields_document_failure(self) -> None:
        client = _client_with_transcript()
        client.download_transcript_vtt.side_effect = RuntimeError("boom")

        items = _run(client, occurrence_work())

        assert len(items) == 1
        failure = items[0]
        assert isinstance(failure, ConnectorFailure)
        assert failure.failed_document is not None
        assert failure.failed_document.document_id == "ZOOM_MEETING_uuid-abc"
        assert failure.exception is not None

    def test_empty_transcript_after_parsing_is_skipped(self) -> None:
        client = _client_with_transcript()
        client.download_transcript_vtt.return_value = "WEBVTT\n"

        assert _run(client, occurrence_work()) == []

    def test_a_session_zoom_no_longer_has_falls_back_to_a_generic_title(self) -> None:
        client = _client_with_transcript()
        client.get_past_meeting_details.side_effect = http_error(404)

        items = _run(client, occurrence_work(start_time=None))

        doc = items[0]
        assert isinstance(doc, Document)
        assert doc.semantic_identifier == "Zoom Meeting 111"
        assert doc.doc_created_at is None

    def test_details_failure_still_yields_document(self) -> None:
        client = _client_with_transcript()
        client.get_past_meeting_details.side_effect = RuntimeError("boom")

        items = _run(client, occurrence_work())

        assert len(items) == 1
        doc = items[0]
        assert isinstance(doc, Document)
        assert doc.semantic_identifier == "Zoom Meeting 111"

    def test_details_fill_in_a_timestamp_discovery_did_not_have(self) -> None:
        client = _client_with_transcript()
        client.get_past_meeting_details.return_value = past_meeting_details(
            topic="Weekly Sync", start_time="2026-01-15T10:00:00Z"
        )

        items = _run(client, occurrence_work(start_time=None))

        doc = items[0]
        assert isinstance(doc, Document)
        assert doc.doc_created_at is not None
        assert doc.doc_updated_at == doc.doc_created_at

    def test_empty_prefetched_topic_still_asks_for_details(self) -> None:
        client = _client_with_transcript()
        client.get_past_meeting_details.return_value = past_meeting_details(
            topic="Weekly Sync", start_time="2026-01-15T10:00:00Z"
        )

        items = _run(client, occurrence_work(topic=""))

        doc = items[0]
        assert isinstance(doc, Document)
        assert doc.semantic_identifier == "Weekly Sync"

    def test_prefetched_topic_skips_details_call(self) -> None:
        client = _client_with_transcript()

        items = _run(client, occurrence_work(topic="Town Hall"))

        doc = items[0]
        assert isinstance(doc, Document)
        assert doc.semantic_identifier == "Town Hall"
        client.get_past_meeting_details.assert_not_called()


class TestSystemicFailuresStopTheRun:
    """Recording a ConnectorFailure lets the attempt finish as a success, and
    an occurrence older than the lag buffer is then never retried. An error
    that will hit every occurrence has to stop the run instead."""

    @pytest.mark.parametrize(
        "error",
        [
            http_error(408),
            http_error(429),
            http_error(500),
            http_error(503),
            requests.ConnectionError("reset"),
            requests.Timeout("timed out"),
            # None of these three is an HTTPError, so code that classifies on status
            # code alone reads a broken exchange as one bad session and skips it.
            requests.exceptions.RetryError("too many 429s"),
            requests.exceptions.ChunkedEncodingError("body stopped early"),
            requests.exceptions.JSONDecodeError("truncated", "{", 1),
            CredentialExpiredError("token expired"),
            InsufficientPermissionsError("scope missing"),
        ],
    )
    def test_fetch_failure_that_outlives_this_occurrence_propagates(
        self, error: Exception
    ) -> None:
        client = _client_with_transcript()
        client.get_recording.side_effect = error

        with pytest.raises(type(error)):
            _run(client, occurrence_work())

    @pytest.mark.parametrize(
        "error",
        [http_error(429), http_error(502), CredentialExpiredError("expired")],
    )
    def test_download_failure_that_outlives_this_occurrence_propagates(
        self, error: Exception
    ) -> None:
        client = _client_with_transcript()
        client.download_transcript_vtt.side_effect = error

        with pytest.raises(type(error)):
            _run(client, occurrence_work())

    @pytest.mark.parametrize("status", [400, 403, 410])
    def test_client_errors_stay_scoped_to_the_one_document(self, status: int) -> None:
        client = _client_with_transcript()
        client.get_recording.side_effect = http_error(status)

        items = _run(client, occurrence_work())

        assert len(items) == 1
        assert isinstance(items[0], ConnectorFailure)

    @pytest.mark.parametrize(
        "error",
        [http_error(429), CredentialExpiredError("expired")],
    )
    def test_a_systemic_details_failure_still_yields_the_document(
        self, error: Exception
    ) -> None:
        # The details call runs last, once the transcript is downloaded, so even
        # a systemic error here costs a title rather than the document. The next
        # occurrence fetches its transcript first and stops the run there.
        client = _client_with_transcript()
        client.get_past_meeting_details.side_effect = error

        items = _run(client, occurrence_work(topic="", start_time=None))

        assert len(items) == 1
        doc = items[0]
        assert isinstance(doc, Document)
        assert doc.semantic_identifier == "Zoom Meeting 111"

    def test_an_http_error_carrying_no_response_is_not_treated_as_systemic(
        self,
    ) -> None:
        client = _client_with_transcript()
        client.get_recording.side_effect = requests.HTTPError("no response")

        items = _run(client, occurrence_work())

        assert len(items) == 1
        assert isinstance(items[0], ConnectorFailure)


class TestTopicComesFromTheTranscript:
    """The transcript already names the session, so the details endpoint is a
    second call for a field we hold, and Zoom caps it at one year."""

    def test_transcript_topic_is_used_without_a_details_call(self) -> None:
        client = _client_with_transcript()
        client.get_recording.return_value = recording_with_transcript(
            download_url="https://zoom.example/transcript.vtt",
            meeting_topic="Quarterly Review",
        )

        docs = _run(client, occurrence_work())

        assert isinstance(docs[0], Document)
        assert docs[0].semantic_identifier == "Quarterly Review"
        client.get_past_meeting_details.assert_not_called()

    def test_details_still_fill_in_when_the_transcript_has_no_topic(self) -> None:
        client = _client_with_transcript()

        docs = _run(client, occurrence_work())

        assert isinstance(docs[0], Document)
        assert docs[0].semantic_identifier == "Weekly Sync"
        client.get_past_meeting_details.assert_called_once_with("uuid-abc")

    def test_discovery_topic_still_wins_over_the_transcript(self) -> None:
        client = _client_with_transcript()
        client.get_recording.return_value = recording_with_transcript(
            download_url="https://zoom.example/transcript.vtt",
            meeting_topic="Quarterly Review",
        )

        docs = _run(client, occurrence_work(topic="From Discovery"))

        assert isinstance(docs[0], Document)
        assert docs[0].semantic_identifier == "From Discovery"

    def test_a_missing_start_time_still_costs_a_details_call(self) -> None:
        client = _client_with_transcript()
        client.get_recording.return_value = recording_with_transcript(
            download_url="https://zoom.example/transcript.vtt",
            meeting_topic="Quarterly Review",
        )

        _run(client, occurrence_work(start_time=None))

        client.get_past_meeting_details.assert_called_once_with("uuid-abc")
