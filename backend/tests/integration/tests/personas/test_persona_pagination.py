from onyx.server.features.persona.constants import (
    ADMIN_AGENTS_RESOURCE,
    AGENTS_RESOURCE,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import DATestUser


def _get_agents_paginated(
    user: DATestUser,
    page_num: int,
    page_size: int,
    include_deleted: bool = False,
    get_editable: bool = False,
    include_default: bool = True,
) -> tuple[dict, int]:
    """Fetches a paginated page of agents, with status code."""
    response = client.get(
        f"{API_SERVER_URL}{AGENTS_RESOURCE}",
        params={
            "page_num": page_num,
            "page_size": page_size,
            "include_deleted": include_deleted,
            "get_editable": get_editable,
            "include_default": include_default,
        },
        headers=user.headers,
        cookies=user.cookies,
    )
    return response.json(), response.status_code


def _get_agents_admin_paginated(
    user: DATestUser,
    page_num: int,
    page_size: int,
    include_deleted: bool = False,
    get_editable: bool = False,
    include_default: bool = True,
) -> tuple[dict, int]:
    """Fetches a paginated page of agents (admin endpoint) with status code."""
    response = client.get(
        f"{API_SERVER_URL}{ADMIN_AGENTS_RESOURCE}",
        params={
            "page_num": page_num,
            "page_size": page_size,
            "include_deleted": include_deleted,
            "get_editable": get_editable,
            "include_default": include_default,
        },
        headers=user.headers,
        cookies=user.cookies,
    )
    response.raise_for_status()
    return response.json(), response.status_code


def test_persona_pagination_basic(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """Test basic pagination - verify correct items and total count."""
    personas_to_create = 25
    personas = []
    for i in range(personas_to_create):
        persona = PersonaManager.create(
            name=f"Test Persona {i}",
            user_performing_action=admin_user,
        )
        personas.append(persona)

    page_0, _ = _get_agents_paginated(admin_user, page_num=0, page_size=10)
    assert "items" in page_0
    assert "total_items" in page_0
    assert len(page_0["items"]) == 10
    assert page_0["total_items"] >= personas_to_create

    # Test page 2 with size 10 (should have 5+ items if only our test personas
    # exist).
    page_2, _ = _get_agents_paginated(admin_user, page_num=2, page_size=10)
    assert len(page_2["items"]) >= 5
    assert page_2["total_items"] >= personas_to_create

    page_beyond, _ = _get_agents_paginated(admin_user, page_num=10, page_size=10)
    assert len(page_beyond["items"]) == 0
    assert page_beyond["total_items"] >= personas_to_create


def test_persona_pagination_ordering(
    admin_user: DATestUser,
) -> None:
    """Test ordering - display_priority ASC nulls last, then ID ASC."""
    persona_a = PersonaManager.create(
        name="Persona A",
        description="This should be second",
        user_performing_action=admin_user,
        display_priority=2,
    )
    persona_b = PersonaManager.create(
        name="Persona B",
        description="This should be first",
        user_performing_action=admin_user,
        display_priority=1,
    )
    persona_c = PersonaManager.create(
        name="Persona C",
        description="This should be third",
        user_performing_action=admin_user,
        display_priority=3,
    )
    persona_d = PersonaManager.create(
        name="Persona D",
        description="This should be fourth",
        user_performing_action=admin_user,
        display_priority=3,
    )

    page_0, _ = _get_agents_paginated(admin_user, page_num=0, page_size=100)

    our_expected_ordered_persona_ids = [
        persona_b.id,
        persona_a.id,
        persona_c.id,
        persona_d.id,
    ]
    our_personas_in_results = [
        p for p in page_0["items"] if p["id"] in our_expected_ordered_persona_ids
    ]
    assert len(our_personas_in_results) == 4
    for i in range(len(our_expected_ordered_persona_ids)):
        assert our_expected_ordered_persona_ids[i] == our_personas_in_results[i]["id"]


def test_persona_pagination_admin_endpoint(
    admin_user: DATestUser,
) -> None:
    """Test admin paginated endpoint returns PersonaSnapshot format."""
    personas_to_create = 5
    for i in range(personas_to_create):
        PersonaManager.create(
            name=f"Admin Test Persona {i}",
            user_performing_action=admin_user,
        )

    page_0, _ = _get_agents_admin_paginated(admin_user, page_num=0, page_size=10)

    assert "items" in page_0
    assert "total_items" in page_0
    assert len(page_0["items"]) >= personas_to_create
    assert page_0["total_items"] >= personas_to_create
    first_persona = page_0["items"][0]
    assert "users" in first_persona
    assert "groups" in first_persona
    assert "user_file_ids" in first_persona


def test_persona_pagination_with_deleted(
    admin_user: DATestUser,
) -> None:
    """Test pagination with include_deleted parameter."""
    # Preconditions
    # Create and delete a persona.
    persona = PersonaManager.create(
        name="To Be Deleted",
        user_performing_action=admin_user,
    )
    PersonaManager.delete(persona, user_performing_action=admin_user)

    # Under test and postconditions
    # Without include_deleted, should not appear.
    page_without_deleted, _ = _get_agents_paginated(
        admin_user, page_num=0, page_size=100, include_deleted=False
    )
    persona_ids_without_deleted = [p["id"] for p in page_without_deleted["items"]]
    assert persona.id not in persona_ids_without_deleted

    page_with_deleted, _ = _get_agents_paginated(
        admin_user, page_num=0, page_size=100, include_deleted=True
    )
    persona_ids_with_deleted = [p["id"] for p in page_with_deleted["items"]]
    assert persona.id in persona_ids_with_deleted

    assert page_with_deleted["total_items"] > page_without_deleted["total_items"]


def test_persona_pagination_page_size_limits(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """Test page_size parameter validation (max 1000)."""
    for i in range(5):
        PersonaManager.create(
            name=f"Size Limit Test {i}",
            user_performing_action=admin_user,
        )

    data, _ = _get_agents_paginated(admin_user, page_num=0, page_size=1)
    assert len(data["items"]) <= 1

    data, _ = _get_agents_paginated(admin_user, page_num=0, page_size=1000)
    # We assume not that many default personas are made.
    assert len(data["items"]) == data["total_items"]

    _, status_code = _get_agents_paginated(admin_user, page_num=0, page_size=1001)
    assert status_code == 422

    _, status_code = _get_agents_paginated(admin_user, page_num=0, page_size=0)
    assert status_code == 422


def test_persona_pagination_count_accuracy(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """Test that total_items count is consistent across pages."""
    created_personas = []
    for i in range(15):
        persona = PersonaManager.create(
            name=f"Count Test {i}",
            user_performing_action=admin_user,
        )
        created_personas.append(persona)

    # Under test and postconditions
    # Fetch first page to get total count.
    page_0, _ = _get_agents_paginated(admin_user, page_num=0, page_size=5)
    total_items = page_0["total_items"]
    assert total_items >= 15

    all_ids_from_pages: set[int] = set()
    num_pages_needed = (total_items + 4) // 5
    for page_num in range(num_pages_needed):
        page, _ = _get_agents_paginated(admin_user, page_num=page_num, page_size=5)
        assert page["total_items"] == total_items, (
            f"Page {page_num} has inconsistent total_items"
        )
        all_ids_from_pages.update(p["id"] for p in page["items"])

    our_ids = {p.id for p in created_personas}
    assert our_ids.issubset(all_ids_from_pages), (
        "All created personas should appear in paginated results"
    )


def test_persona_pagination_user_permissions(
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    """Test that pagination respects user permissions."""
    private_persona = PersonaManager.create(
        name="Private Persona",
        description="Not shared",
        is_public=False,
        user_performing_action=admin_user,
    )
    public_persona = PersonaManager.create(
        name="Public Persona",
        description="Shared with all",
        is_public=True,
        user_performing_action=admin_user,
    )

    admin_page, _ = _get_agents_paginated(admin_user, page_num=0, page_size=100)
    admin_ids = {p["id"] for p in admin_page["items"]}
    assert private_persona.id in admin_ids
    assert public_persona.id in admin_ids

    # Basic user should only see public persona.
    user_page, _ = _get_agents_paginated(basic_user, page_num=0, page_size=100)
    user_ids = {p["id"] for p in user_page["items"]}
    assert private_persona.id not in user_ids
    assert public_persona.id in user_ids

    assert admin_page["total_items"] > user_page["total_items"]
