import pytest
from pydantic import ValidationError

from onyx.integrations.integration_catalog import CATALOG
from onyx.integrations.models import CatalogSetup, CatalogSetupStep


def test_a_step_names_only_a_value_that_the_setup_page_can_show() -> None:
    assert (
        CatalogSetupStep(text="Add it.", shows="redirect_uri").shows == "redirect_uri"
    )
    with pytest.raises(ValidationError):
        CatalogSetupStep.model_validate({"text": "Add it.", "shows": "client_id"})


def test_a_step_that_shows_the_enable_command_needs_one() -> None:
    step = CatalogSetupStep(text="Run this command.", shows="enable_command")
    with pytest.raises(ValidationError, match="enable command"):
        CatalogSetup(steps=(step,))
    assert CatalogSetup(steps=(step,), enable_command="gcloud services enable x")


def test_each_value_shows_only_where_a_step_names_it() -> None:
    shown = {
        key: [step.shows for step in entry.setup.steps if step.shows]
        for key, entry in CATALOG.items()
    }
    assert shown == {
        "google_workspace": ["enable_command", "scopes", "redirect_uri"],
        "github": ["redirect_uri"],
        "hubspot": ["redirect_uri"],
        "linear": [],
        "notion": ["redirect_uri"],
        "slack": ["redirect_uri"],
    }
