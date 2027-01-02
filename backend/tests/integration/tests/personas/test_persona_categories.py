from uuid import uuid4

import httpx2
import pytest

from tests.integration.common_utils.managers.persona import PersonaLabelManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestPersonaLabel, DATestUser


def test_persona_label_management(reset: None) -> None:  # noqa: ARG001
    admin_user: DATestUser = UserManager.create(name="admin_user")

    persona_label = DATestPersonaLabel(
        id=None,
        name=f"Test label {uuid4()}",
    )
    persona_label = PersonaLabelManager.create(
        label=persona_label,
        user_performing_action=admin_user,
    )
    print(f"Created persona label {persona_label.name} with id {persona_label.id}")

    PersonaLabelManager.verify(
        label=persona_label,
        user_performing_action=admin_user,
    )

    regular_user: DATestUser = UserManager.create(name="regular_user")

    updated_persona_label = DATestPersonaLabel(
        id=persona_label.id,
        name=f"Updated {persona_label.name}",
    )
    with pytest.raises(httpx2.HTTPStatusError) as exc_info:
        PersonaLabelManager.update(
            label=updated_persona_label,
            user_performing_action=regular_user,
        )
    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == 403

    PersonaLabelManager.verify(
        label=persona_label,
        user_performing_action=admin_user,
    )

    with pytest.raises(httpx2.HTTPStatusError) as exc_info:
        PersonaLabelManager.delete(
            label=persona_label,
            user_performing_action=regular_user,
        )
    assert exc_info.value.response.status_code == 403

    PersonaLabelManager.verify(
        label=persona_label,
        user_performing_action=admin_user,
    )

    updated_persona_label.name = f"Updated {persona_label.name}"
    updated_persona_label = PersonaLabelManager.update(
        label=updated_persona_label,
        user_performing_action=admin_user,
    )
    print(f"Updated persona label to {updated_persona_label.name}")

    PersonaLabelManager.verify(
        label=updated_persona_label,
        user_performing_action=admin_user,
    )

    PersonaLabelManager.delete(
        label=persona_label,
        user_performing_action=admin_user,
    )
    print(f"Deleted persona label {persona_label.name} with id {persona_label.id}")

    assert persona_label.id not in {
        label.id for label in PersonaLabelManager.get_all(admin_user)
    }, "Persona label should not exist after deletion by admin"
