"""Read only built-in text documents for the local workspace's Sync action."""

from io import BytesIO

from onyx.db.seeding import chat_history_seeding
from onyx.file_processing.extract_file_text import extract_result_from_text_file

_DOCUMENTS = {
    "Handbook": (
        b'#ONYX_METADATA={"title":"Onboarding"}\nMeet your mentor and request access to the team calendar.',
        b'#ONYX_METADATA={"title":"Time off"}\nAdd your dates and your backup to the team calendar.',
    ),
    "Support archive": (
        b'#ONYX_METADATA={"title":"Login recovery"}\nSend a fresh link after the previous one expires.',
        b'#ONYX_METADATA={"title":"Export timeout"}\nSplit the report into weekly date ranges.',
    ),
    "Research notes": (
        b'#ONYX_METADATA={"title":"Search interviews"}\nReaders want a date filter for archived reports.',
        b'#ONYX_METADATA={"title":"Prototype test"}\nFour participants found the filter without a hint.',
    ),
    "Roadmap": (
        b'#ONYX_METADATA={"title":"April pilot"}\nInvite five teams to test the new filters.',
        b'#ONYX_METADATA={"title":"May rollout"}\nRelease the filters after the pilot feedback review.',
    ),
    "Partner wiki": (
        b'#ONYX_METADATA={"title":"Partner intake"}\nCollect the customer name and the proposed start date.',
        b'#ONYX_METADATA={"title":"Kickoff"}\nAgree on milestones and share the support contacts.',
    ),
}
CONNECTOR_TITLES = tuple(_DOCUMENTS)


def sync_example(title: str) -> str:
    if not chat_history_seeding.LOCAL_SEEDING:
        raise ValueError("Connector demos require a local development database.")
    name, _, suffix = title.rpartition(" ")
    documents = _DOCUMENTS.get(name if suffix.isdecimal() else title)
    if not documents:
        raise ValueError("Unknown demo connector.")

    # The general file extractor can send data to a configured Unstructured API.
    results = [extract_result_from_text_file(BytesIO(raw)) for raw in documents]
    titles = ", ".join(doc.metadata["title"] for doc in results)
    words = sum(len(doc.text_content.split()) for doc in results)
    return f"Read {len(results)} documents · {words} words · {titles}"
