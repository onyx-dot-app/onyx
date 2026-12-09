from unittest.mock import MagicMock, patch

from onyx.db.llm import apply_image_model_changes__no_commit
from onyx.db.models import ModelConfiguration
from onyx.server.manage.llm.models import ImageModelRequest


def test_a_new_image_deployment_stores_its_base_model() -> None:
    session = MagicMock()
    session.scalars.return_value = []
    with patch("onyx.db.llm.add_image_generation_flow__no_commit"):
        apply_image_model_changes__no_commit(
            session,
            3,
            [
                ImageModelRequest(
                    name="team-images", is_enabled=True, base_model="gpt-image-1"
                )
            ],
            roles_by_model_id={},
            prior_state={},
        )

    (added,) = [
        call.args[0]
        for call in session.add.call_args_list
        if isinstance(call.args[0], ModelConfiguration)
    ]
    assert added.name == "team-images"
    assert added.base_model == "gpt-image-1"


def test_an_explicit_null_clears_a_saved_image_rows_base_model() -> None:
    saved = ModelConfiguration(
        id=7,
        llm_provider_id=3,
        name="team-images",
        is_enabled=True,
        base_model="gpt-image-1",
    )
    session = MagicMock()
    session.scalars.return_value = [saved]
    request = [ImageModelRequest(name="team-images", is_enabled=True, base_model=None)]
    with patch("onyx.db.llm.add_image_generation_flow__no_commit"):
        apply_image_model_changes__no_commit(
            session, 3, request, roles_by_model_id={}, prior_state={}
        )
    assert saved.base_model is None

    saved.base_model = "gpt-image-1"
    with patch("onyx.db.llm.add_image_generation_flow__no_commit"):
        apply_image_model_changes__no_commit(
            session,
            3,
            [ImageModelRequest(name="team-images", is_enabled=True)],
            roles_by_model_id={},
            prior_state={},
        )
    assert saved.base_model == "gpt-image-1"
