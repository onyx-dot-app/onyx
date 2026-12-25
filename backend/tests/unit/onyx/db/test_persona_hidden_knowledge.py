from onyx.db.persona import merge_hidden_knowledge_ids


def test_keeps_attached_nodes_the_editor_cannot_read() -> None:
    assert merge_hidden_knowledge_ids(
        requested_ids=[1],
        attached_ids=[1, 2, 3],
        readable_attached_ids=[1, 2],
    ) == {1, 3}


def test_editor_removes_a_readable_node() -> None:
    assert (
        merge_hidden_knowledge_ids(
            requested_ids=[],
            attached_ids=[1, 2],
            readable_attached_ids=[1, 2],
        )
        == set()
    )


def test_editor_adds_a_node() -> None:
    assert merge_hidden_knowledge_ids(
        requested_ids=[1, 4],
        attached_ids=[1, 2],
        readable_attached_ids=[1],
    ) == {1, 2, 4}


def test_new_agent_has_no_hidden_nodes() -> None:
    assert merge_hidden_knowledge_ids(
        requested_ids=[5],
        attached_ids=[],
        readable_attached_ids=[],
    ) == {5}


def test_keeps_attached_documents_the_editor_cannot_read() -> None:
    assert merge_hidden_knowledge_ids(
        requested_ids=["doc-a", "doc-c"],
        attached_ids=["doc-a", "doc-b"],
        readable_attached_ids=["doc-a"],
    ) == {"doc-a", "doc-b", "doc-c"}
