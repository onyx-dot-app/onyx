"""Tests for license API utilities."""

import inspect
from collections.abc import Generator
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from types import FunctionType
from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.server.license.api import (
    claim_license,
    delete_license,
    downgrade_to_community,
    get_license_status,
    get_seat_usage,
    refresh_license_cache_endpoint,
    upload_license,
)
from ee.onyx.server.license.models import LicenseMetadata, LicensePayload, PlanType
from ee.onyx.utils.license import (
    LicenseNotStoredError,
    LicenseRejectedError,
    normalize_license_file,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.settings.models import ApplicationStatus


@pytest.fixture(autouse=True)
def free_claim_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "ee.onyx.server.license.api.claim_cooldown_is_active", lambda: False
    )


class TestNormalizeLicenseFile:
    """Reduces a .lic file to the bare base64 blob."""

    def test_strips_pem_delimiters(self) -> None:
        """Content wrapped in PEM delimiters is extracted correctly."""
        content = """-----BEGIN ONYX LICENSE-----
eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ==
-----END ONYX LICENSE-----"""

        result = normalize_license_file(content)

        assert result == "eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ=="

    def test_joins_wrapped_base64_into_one_line(self) -> None:
        """A wrapped file must collapse to a single line.

        The stored blob is later sent as a Bearer token, and a header value
        containing newlines is rejected before the request is sent.
        """
        content = """-----BEGIN ONYX LICENSE-----
eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjog
IjEuMCIsICJ0ZW5hbnRfaWQiOiAidGVz
dCJ9LCAic2lnbmF0dXJlIjogImFiYyJ9
-----END ONYX LICENSE-----"""

        result = normalize_license_file(content)

        assert "\n" not in result
        assert result == (
            "eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjog"
            "IjEuMCIsICJ0ZW5hbnRfaWQiOiAidGVz"
            "dCJ9LCAic2lnbmF0dXJlIjogImFiYyJ9"
        )

    def test_returns_unchanged_without_delimiters(self) -> None:
        """Content without PEM delimiters is returned unchanged."""
        content = "eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ=="

        result = normalize_license_file(content)

        assert result == content

    def test_handles_whitespace(self) -> None:
        """Leading/trailing whitespace is handled correctly."""
        content = """
  -----BEGIN ONYX LICENSE-----
eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ==
-----END ONYX LICENSE-----
  """

        result = normalize_license_file(content)

        assert result == "eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ=="

    def test_partial_delimiters_keep_their_marker(self) -> None:
        """Only a matched pair is a license file, so a lone marker stays and
        the blob fails signature verification rather than being half-accepted.
        Whitespace still collapses, since that is unconditional."""
        begin_only = """-----BEGIN ONYX LICENSE-----
eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ=="""

        end_only = """eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ==
-----END ONYX LICENSE-----"""

        assert normalize_license_file(begin_only) == "".join(begin_only.split())
        assert normalize_license_file(end_only) == "".join(end_only.split())

    def test_trailing_newlines_stripped_from_raw_input(self) -> None:
        """Raw license strings with trailing newlines from user paste are cleaned."""
        content = "eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ==\n\n"

        result = normalize_license_file(content)

        assert result == "eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ=="

    def test_trailing_newlines_stripped_after_pem(self) -> None:
        """Inner content with trailing newlines after PEM stripping is cleaned."""
        content = """-----BEGIN ONYX LICENSE-----
eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ==

-----END ONYX LICENSE-----"""

        result = normalize_license_file(content)

        assert result == "eyJwYXlsb2FkIjogeyJ2ZXJzaW9uIjogIjEuMCJ9fQ=="


class TestClaimLicenseBustsBillingCache:
    """The cached snapshot feeds the plan, period end and status the page
    renders, so a claim that leaves it cached shows the pre-change plan."""

    @patch("ee.onyx.server.license.api.invalidate_billing_info_cache")
    @patch("ee.onyx.server.license.api.reclaim_license_from_control_plane")
    @patch("ee.onyx.server.license.api.MULTI_TENANT", False)
    def test_reclaim_busts_the_billing_snapshot(
        self,
        mock_reclaim: MagicMock,
        mock_invalidate: MagicMock,
    ) -> None:
        """A subscription changed outside the product reaches the instance only
        through this endpoint."""

        now = datetime.now(timezone.utc)
        mock_reclaim.return_value = LicensePayload(
            version="1.0",
            tenant_id="tenant_123",
            organization_name="Test Org",
            issued_at=now,
            expires_at=now + timedelta(days=30),
            seats=10,
            plan_type=PlanType.MONTHLY,
        )

        claim_license(_=MagicMock(), db_session=MagicMock())

        mock_invalidate.assert_called_once()

    @patch("ee.onyx.server.license.api.invalidate_billing_info_cache")
    @patch("ee.onyx.server.license.api.reclaim_license_from_control_plane")
    @patch("ee.onyx.server.license.api.MULTI_TENANT", False)
    def test_a_failed_claim_leaves_the_snapshot_alone(
        self,
        mock_reclaim: MagicMock,
        mock_invalidate: MagicMock,
    ) -> None:
        """Dropping the entry on failure would send the next reader to the
        upstream that just failed."""

        mock_reclaim.side_effect = LicenseNotStoredError("nothing stored")

        with pytest.raises(OnyxError):
            claim_license(_=MagicMock(), db_session=MagicMock())

        mock_invalidate.assert_not_called()


class TestClaimSurfacesWhyItFailed:
    """A rejected license and an absent one need different instructions.
    Collapsing them into one message points an admin whose license was refused
    at a checkout that is not their problem."""

    @patch("ee.onyx.server.license.api.invalidate_billing_info_cache")
    @patch("ee.onyx.server.license.api.reclaim_license_from_control_plane")
    @patch("ee.onyx.server.license.api.MULTI_TENANT", False)
    def test_a_rejection_reports_the_upstream_reason(
        self, mock_reclaim: MagicMock, _mock_invalidate: MagicMock
    ) -> None:
        mock_reclaim.side_effect = LicenseRejectedError(
            "Invalid license: Invalid license signature"
        )

        with pytest.raises(OnyxError) as exc:
            claim_license(_=MagicMock(), db_session=MagicMock())

        assert "Invalid license" in str(exc.value.detail)
        assert "session_id" not in str(exc.value.detail)

    @patch("ee.onyx.server.license.api.invalidate_billing_info_cache")
    @patch("ee.onyx.server.license.api.reclaim_license_from_control_plane")
    @patch("ee.onyx.server.license.api.MULTI_TENANT", False)
    def test_nothing_stored_still_points_at_checkout(
        self, mock_reclaim: MagicMock, _mock_invalidate: MagicMock
    ) -> None:
        mock_reclaim.side_effect = LicenseNotStoredError("nothing stored")

        with pytest.raises(OnyxError) as exc:
            claim_license(_=MagicMock(), db_session=MagicMock())

        assert "session_id" in str(exc.value.detail)


class TestClaimUsesTheCheckoutSession:
    """The session_id branch is how a fresh Stripe checkout becomes a license.
    It is also the branch that makes the 30s control-plane call."""

    @patch("ee.onyx.server.license.api.invalidate_billing_info_cache")
    @patch("ee.onyx.server.license.api.verify_and_store_license")
    @patch("ee.onyx.server.license.api.license_from_control_plane_response")
    @patch("ee.onyx.server.license.api.requests.post")
    @patch("ee.onyx.server.license.api.MULTI_TENANT", False)
    def test_a_checkout_session_is_exchanged_for_a_license(
        self,
        mock_post: MagicMock,
        mock_from_response: MagicMock,
        mock_store: MagicMock,
        mock_invalidate: MagicMock,
    ) -> None:
        now = datetime.now(timezone.utc)
        mock_store.return_value = LicensePayload(
            version="1.0",
            tenant_id="tenant_123",
            organization_name="Test Org",
            issued_at=now,
            expires_at=now + timedelta(days=30),
            seats=10,
            plan_type=PlanType.MONTHLY,
        )

        result = claim_license(
            session_id="cs_test_123", _=MagicMock(), db_session=MagicMock()
        )

        assert result.success
        mock_post.return_value.raise_for_status.assert_called_once()
        mock_from_response.assert_called_once_with(mock_post.return_value)
        # The checkout id is attacker-supplied, so the stored tenant must win.
        assert mock_store.call_args.kwargs["keep_stored_tenant"] is True
        mock_invalidate.assert_called_once()

    @patch("ee.onyx.server.license.api.reclaim_license_from_control_plane")
    @patch("ee.onyx.server.license.api.requests.post")
    @patch("ee.onyx.server.license.api.MULTI_TENANT", False)
    def test_without_a_session_id_it_reclaims_instead(
        self, mock_post: MagicMock, mock_reclaim: MagicMock
    ) -> None:
        """Guards the branch split: no checkout call on the reclaim path."""
        mock_reclaim.side_effect = LicenseNotStoredError("nothing stored")

        with pytest.raises(OnyxError):
            claim_license(_=MagicMock(), db_session=MagicMock())

        mock_reclaim.assert_called_once()
        mock_post.assert_not_called()


_DOWNGRADE_STEPS: list[str] = [
    "delete_all_personal_index_data__no_commit",
    "make_all_cc_pairs_public__no_commit",
    "remove_custom_user_groups__no_commit",
    "disable_paid_features__no_commit",
    "send_connector_deletion_check",
    "finish_user_delete",
    "invalidate_provider_listing_cache",
    "reset_enterprise_settings",
    "clear_chat_retention",
    "db_delete_license",
]


@pytest.fixture
def downgrade_steps() -> Generator[MagicMock, None, None]:
    """Every step of the downgrade mocked under one parent, which records the
    order they ran in."""
    steps: MagicMock = MagicMock()
    with ExitStack() as stack:
        for name in _DOWNGRADE_STEPS:
            mock = stack.enter_context(patch(f"ee.onyx.server.license.api.{name}"))
            steps.attach_mock(mock, name)
        steps.make_all_cc_pairs_public__no_commit.return_value = [1, 2]
        steps.remove_custom_user_groups__no_commit.return_value = 3
        steps.delete_all_personal_index_data__no_commit.return_value = True
        yield steps


def _license_metadata(status: ApplicationStatus) -> LicenseMetadata:
    """The gate reads only the status, so the dates are placeholders."""
    now = datetime.now(timezone.utc)
    return LicenseMetadata(
        tenant_id="public",
        seats=10,
        used_seats=1,
        plan_type=PlanType.ANNUAL,
        issued_at=now,
        expires_at=now,
        status=status,
    )


class TestDowngradeToCommunity:
    @patch(
        "ee.onyx.server.license.api.get_license_metadata",
        return_value=_license_metadata(ApplicationStatus.GATED_ACCESS),
    )
    @patch("ee.onyx.server.license.api.MULTI_TENANT", False)
    def test_the_license_goes_last(
        self, _mock_get_metadata: MagicMock, downgrade_steps: MagicMock
    ) -> None:
        """Removed earlier, a later failure would leave an unlicensed deployment
        that still holds synced permissions and running paid features."""
        db_session = MagicMock()
        downgrade_steps.attach_mock(db_session.commit, "commit")

        response = downgrade_to_community(user=MagicMock(), db_session=db_session)

        assert response.connectors_made_public == 2
        assert response.user_groups_removed == 3
        assert [call[0] for call in downgrade_steps.mock_calls] == [
            "delete_all_personal_index_data__no_commit",
            "make_all_cc_pairs_public__no_commit",
            "remove_custom_user_groups__no_commit",
            "disable_paid_features__no_commit",
            "commit",
            "send_connector_deletion_check",
            "finish_user_delete",
            "invalidate_provider_listing_cache",
            "reset_enterprise_settings",
            "clear_chat_retention",
            "db_delete_license",
        ]

    @patch("ee.onyx.server.license.api.MULTI_TENANT", True)
    def test_cloud_is_rejected_untouched(self, downgrade_steps: MagicMock) -> None:
        with pytest.raises(OnyxError):
            downgrade_to_community(user=MagicMock(), db_session=MagicMock())

        assert not downgrade_steps.mock_calls

    @pytest.mark.parametrize(
        "status",
        [
            ApplicationStatus.ACTIVE,
            ApplicationStatus.PAYMENT_REMINDER,
            ApplicationStatus.GRACE_PERIOD,
        ],
    )
    @patch("ee.onyx.server.license.api.get_license_metadata")
    @patch("ee.onyx.server.license.api.MULTI_TENANT", False)
    def test_a_license_before_lockout_is_refused_untouched(
        self,
        mock_get_metadata: MagicMock,
        status: ApplicationStatus,
        downgrade_steps: MagicMock,
    ) -> None:
        """A direct call must not drop a license the UI would not offer to drop."""
        mock_get_metadata.return_value = _license_metadata(status)

        with pytest.raises(OnyxError) as exc_info:
            downgrade_to_community(user=MagicMock(), db_session=MagicMock())

        assert exc_info.value.error_code == OnyxErrorCode.CONFLICT
        assert not downgrade_steps.mock_calls

    @patch("ee.onyx.server.settings.api.has_perm_synced_cc_pairs", return_value=True)
    @patch("ee.onyx.server.settings.api.get_session_with_current_tenant")
    @patch("ee.onyx.server.license.api.get_license_metadata", return_value=None)
    @patch("ee.onyx.server.license.api.MULTI_TENANT", False)
    def test_no_license_with_perm_synced_data_downgrades(
        self,
        _mock_get_metadata: MagicMock,
        _mock_session: MagicMock,
        _mock_has_perm_synced: MagicMock,
        downgrade_steps: MagicMock,
    ) -> None:
        """With no license, a perm-synced connector locks the UI, so the
        downgrade proceeds."""
        downgrade_to_community(user=MagicMock(), db_session=MagicMock())

        downgrade_steps.db_delete_license.assert_called_once()

    @patch("ee.onyx.server.settings.api.has_perm_synced_cc_pairs", return_value=False)
    @patch("ee.onyx.server.settings.api.get_session_with_current_tenant")
    @patch("ee.onyx.server.license.api.get_license_metadata", return_value=None)
    @patch("ee.onyx.server.license.api.MULTI_TENANT", False)
    def test_no_license_without_perm_synced_data_is_refused(
        self,
        _mock_get_metadata: MagicMock,
        _mock_session: MagicMock,
        _mock_has_perm_synced: MagicMock,
        downgrade_steps: MagicMock,
    ) -> None:
        with pytest.raises(OnyxError) as exc_info:
            downgrade_to_community(user=MagicMock(), db_session=MagicMock())

        assert exc_info.value.error_code == OnyxErrorCode.CONFLICT
        assert not downgrade_steps.mock_calls


class TestLicenseHandlersStayOffTheEventLoop:
    """Every handler blocks: control-plane HTTP, sync SQLAlchemy, RSA verify
    that reads a key off disk, Redis. Declared `async def` they run on the
    event loop and stall the whole worker. Ruff's ASYNC210 only catches the one
    that calls `requests` by hand, so the rest are guarded here."""

    @pytest.mark.parametrize(
        "handler",
        [
            get_license_status,
            get_seat_usage,
            claim_license,
            upload_license,
            refresh_license_cache_endpoint,
            delete_license,
            downgrade_to_community,
        ],
    )
    def test_the_handler_is_not_a_coroutine_function(
        self, handler: FunctionType
    ) -> None:
        assert not inspect.iscoroutinefunction(handler), (
            f"{handler.__name__} must stay sync `def` so FastAPI runs it in the "
            "threadpool; see the module docstring."
        )
