from onyx.configs.constants import SLACK_SERVICE_ACCOUNT_EMAIL
from onyx.db.api_key import get_api_key_fake_email, is_api_key_email_address


def test_an_api_key_address_matches_by_its_full_form() -> None:
    assert is_api_key_email_address(
        get_api_key_fake_email("nightly-sync", "2f3c8a10").lower()
    )
    assert is_api_key_email_address(get_api_key_fake_email("sync@corp", "2f3c8a10"))
    assert is_api_key_email_address(SLACK_SERVICE_ACCOUNT_EMAIL)


def test_a_person_on_a_lookalike_domain_is_not_an_api_key() -> None:
    assert not is_api_key_email_address("user@notonyxapikey.ai")
    assert not is_api_key_email_address("api_key__x@corp.com")
