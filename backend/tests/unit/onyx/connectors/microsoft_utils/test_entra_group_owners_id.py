import pytest

from onyx.connectors.microsoft_utils.sharepoint_principals import (
    entra_group_owners_id,
)

GROUP_ID = "22222222-2222-2222-2222-222222222222"


@pytest.mark.parametrize(
    ("identifier", "expected"),
    [
        (f"c:0o.c|federateddirectoryclaimprovider|{GROUP_ID}_o", GROUP_ID),
        (f"{GROUP_ID}_o", GROUP_ID),
        (f"{GROUP_ID.upper()}_O", GROUP_ID.upper()),
        (f"c:0o.c|federateddirectoryclaimprovider|{GROUP_ID}", None),
        (f"c:0t.c|tenant|{GROUP_ID}", None),
        (GROUP_ID, None),
        ("Finance Owners", None),
        (f"x{GROUP_ID}_o", None),
    ],
)
def test_entra_group_owners_id(identifier: str, expected: str | None) -> None:
    assert entra_group_owners_id(identifier) == expected
