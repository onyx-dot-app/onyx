from uuid import uuid4

import pytest
from pydantic import ValidationError

from onyx.db.library_types import ItemKind, LibraryItemRef


def test_library_item_ref_is_hashable_and_equal_by_value() -> None:
    item_id = uuid4()
    first = LibraryItemRef(kind=ItemKind.FILE, id=item_id)
    second = LibraryItemRef(kind=ItemKind.FILE, id=item_id)
    folder = LibraryItemRef(kind=ItemKind.FOLDER, id=item_id)

    assert first == second
    assert hash(first) == hash(second)
    assert first != folder
    assert {first: "a"}[second] == "a"
    assert len({first, second, folder}) == 2


def test_library_item_ref_is_frozen() -> None:
    ref = LibraryItemRef(kind=ItemKind.FILE, id=uuid4())
    with pytest.raises(ValidationError):
        ref.id = uuid4()  # ty: ignore[invalid-assignment]
