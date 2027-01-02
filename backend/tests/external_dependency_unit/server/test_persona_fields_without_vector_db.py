"""With the vector DB disabled, a field save checks only the knowledge it sends."""

from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.db.models import DocumentSet
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.persona import api
from onyx.server.features.persona.models import PersonaPatchRequest
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
)

pytestmark = pytest.mark.usefixtures("tenant_context")


def test_an_agent_with_document_sets_changes_its_avatar_without_the_vector_db(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    owner = make_test_user("persona-fields-lite")
    persona = create_test_persona(db_session, owner)
    document_set = DocumentSet(name=f"lite-{uuid4().hex[:8]}")
    persona.document_sets.append(document_set)
    db_session.commit()

    with patch.object(api, "DISABLE_VECTOR_DB", True):
        saved = api.patch_persona_fields(
            persona_id=persona.id,
            request=PersonaPatchRequest(icon_name="Info"),
            user=owner,
            db_session=db_session,
        )
        assert saved.icon_name == "Info"
        with pytest.raises(OnyxError):
            api.patch_persona_fields(
                persona_id=persona.id,
                request=PersonaPatchRequest(document_set_ids=[document_set.id]),
                user=owner,
                db_session=db_session,
            )
