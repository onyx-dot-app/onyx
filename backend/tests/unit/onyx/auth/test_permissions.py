"""
Unit tests for onyx.auth.permissions — pure logic and FastAPI dependency.
"""

from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest
from fastapi import Request

from onyx.auth.permissions import (
    ALL_PERMISSIONS,
    CE_UNGATED_PERMISSIONS,
    DEFAULT_GROUP_TOGGLEABLE_PERMISSIONS,
    IMPLIED_PERMISSIONS,
    NON_TOGGLEABLE_PERMISSIONS,
    PERMISSION_REGISTRY,
    get_effective_permissions,
    has_explicit_permission,
    has_global_permission,
    has_permission,
    require_permission,
    resolve_effective_permissions,
)
from onyx.auth.users import get_anonymous_user
from onyx.db.enums import Permission, PermissionAuthority
from onyx.db.permissions import parse_permission_values
from onyx.db.plugin import assert_can_create_plugins
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.variable_functionality import global_version


def _request(token_scopes: list[Permission] | None = None) -> Request:
    """Fake request whose state carries (or omits) token scopes.

    Omitted token_scopes mimics session / API-key auth — getattr returns None,
    i.e. no token-side restriction.
    """
    state = SimpleNamespace()
    if token_scopes is not None:
        state.token_scopes = token_scopes
    return cast(Request, SimpleNamespace(state=state))


class TestResolveEffectivePermissions:
    def test_empty_set(self) -> None:
        assert resolve_effective_permissions(set()) == set()

    def test_basic_implies_api_surface_scopes(self) -> None:
        result = resolve_effective_permissions({"basic"})
        assert result == {
            "basic",
            "read:search",
            "read:chat",
            "write:chat",
            "generate:image",
            "use:llm_gateway",
        }

    def test_write_chat_implies_read_chat(self) -> None:
        result = resolve_effective_permissions({"write:chat"})
        assert result == {"write:chat", "read:chat"}

    def test_read_search_no_implications(self) -> None:
        result = resolve_effective_permissions({"read:search"})
        assert result == {"read:search"}

    def test_basic_does_not_imply_connector_or_document_set_reads(self) -> None:
        """The search filter listings are gated on read:search, never on
        READ_CONNECTORS (the admin connector surface) or READ_DOCUMENT_SETS
        (see every document set)."""
        basic = resolve_effective_permissions({"basic"})
        assert "read:connectors" not in basic
        assert "read:document_sets" not in basic

    def test_basic_does_not_imply_read_admin(self) -> None:
        """read:admin is admin-only — basic principals must never gain it."""
        assert "read:admin" not in resolve_effective_permissions({"basic"})

    def test_write_chat_does_not_imply_search(self) -> None:
        """The chat write surface must not leak into the search surface."""
        assert "read:search" not in resolve_effective_permissions({"write:chat"})

    def test_manage_service_account_api_keys_implies_groups_and_agents(self) -> None:
        result = resolve_effective_permissions({"manage:service_account_api_keys"})
        assert result == {
            "manage:service_account_api_keys",
            "read:user_groups",
            "read:agents",
        }

    def test_add_agents_implies_nothing(self) -> None:
        """ADD_AGENTS must NOT imply READ_AGENTS — creating agents grants no see-all."""
        assert resolve_effective_permissions({"add:agents"}) == {"add:agents"}

    def test_manage_agents_implies_add_and_reads(self) -> None:
        """manage:agents implies add:agents and the reads, analytics included."""
        result = resolve_effective_permissions({"manage:agents"})
        assert result == {
            "manage:agents",
            "add:agents",
            "read:agents",
            "read:document_sets",
            "read:agent_analytics",
        }

    def test_manage_connectors_chain(self) -> None:
        # read:user_groups comes along because assigning a connector to groups is
        # part of creating one — same reason manage:document_sets implies it.
        result = resolve_effective_permissions({"manage:connectors"})
        assert result == {
            "manage:connectors",
            "read:connectors",
            "read:user_groups",
        }

    def test_manage_document_sets(self) -> None:
        result = resolve_effective_permissions({"manage:document_sets"})
        assert result == {
            "manage:document_sets",
            "read:document_sets",
            "read:connectors",
            "read:user_groups",
        }

    def test_manage_user_groups_implies_all_reads(self) -> None:
        result = resolve_effective_permissions({"manage:user_groups"})
        assert result == {
            "manage:user_groups",
            "read:connectors",
            "read:document_sets",
            "read:agents",
            "read:users",
            "read:user_groups",
        }

    def test_manage_llms_implies_reads(self) -> None:
        result = resolve_effective_permissions({"manage:llms"})
        assert result == {
            "manage:llms",
            "read:user_groups",
            "read:agents",
            "read:users",
        }

    def test_admin_override(self) -> None:
        result = resolve_effective_permissions({"admin"})
        assert result == set(ALL_PERMISSIONS)

    def test_admin_with_others(self) -> None:
        result = resolve_effective_permissions({"admin", "basic"})
        assert result == set(ALL_PERMISSIONS)

    def test_multi_group_union(self) -> None:
        result = resolve_effective_permissions(
            {"add:agents", "manage:connectors", "basic"}
        )
        assert result == {
            "basic",
            "read:search",
            "read:chat",
            "write:chat",
            "generate:image",
            "use:llm_gateway",
            "add:agents",
            "manage:connectors",
            "read:connectors",
            "read:user_groups",
        }

    def test_toggle_permission_no_implications(self) -> None:
        result = resolve_effective_permissions({"read:agent_analytics"})
        assert result == {"read:agent_analytics"}

    def test_all_permissions_for_admin(self) -> None:
        result = resolve_effective_permissions({"admin"})
        assert len(result) == len(ALL_PERMISSIONS)

    def test_admin_includes_api_surface_scopes(self) -> None:
        result = resolve_effective_permissions({"admin"})
        assert {"read:search", "read:chat", "write:chat", "read:admin"} <= result

    def test_craft_sandbox_scope_is_least_privilege(self) -> None:
        """The Craft sandbox PAT may only company-search — it must NOT inherit the
        chat surfaces (the reason it isn't `basic`)."""
        result = resolve_effective_permissions({"craft_sandbox"})
        assert result == {
            "craft_sandbox",
            "read:search",
            "generate:image",
            "use:llm_gateway",
        }
        assert "read:chat" not in result
        assert "write:chat" not in result
        assert "basic" not in result


class TestGetEffectivePermissions:
    def setup_method(self) -> None:
        """Ensure EE mode is set so CE ungating does not interfere."""
        global_version.set_ee()

    def teardown_method(self) -> None:
        global_version.unset_ee()

    def test_expands_implied_permissions(self) -> None:
        """Column stores only granted; get_effective_permissions expands implied. ADD_AGENTS
        implies nothing — it must not grant READ_AGENTS (see-all-agents)."""
        user = MagicMock()
        user.effective_permissions = ["add:agents"]
        result = get_effective_permissions(user)
        assert result == {Permission.ADD_AGENTS}

    def test_admin_expands_to_all(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["admin"]
        result = get_effective_permissions(user)
        assert result == set(Permission)

    def test_basic_expands_to_api_surface_scopes(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["basic"]
        result = get_effective_permissions(user)
        assert result == {
            Permission.BASIC_ACCESS,
            Permission.READ_SEARCH,
            Permission.READ_CHAT,
            Permission.WRITE_CHAT,
            Permission.GENERATE_IMAGE,
            Permission.USE_LLM_GATEWAY,
        }

    def test_empty_column_in_ee(self) -> None:
        user = MagicMock()
        user.effective_permissions = []
        result = get_effective_permissions(user)
        assert result == set()


class TestCEUngatedPermissions:
    """Verify CE_UNGATED_PERMISSIONS are auto-granted in CE but not in EE."""

    def setup_method(self) -> None:
        global_version.unset_ee()

    def teardown_method(self) -> None:
        global_version.unset_ee()

    def test_basic_user_gets_ungated_permissions_in_ce(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["basic"]
        result = get_effective_permissions(user)
        assert Permission.ADD_AGENTS in result
        assert Permission.READ_AGENTS not in result  # ADD_AGENTS doesn't grant see-all
        assert Permission.BASIC_ACCESS in result

    def test_empty_user_gets_ungated_permissions_in_ce(self) -> None:
        user = MagicMock()
        user.effective_permissions = []
        result = get_effective_permissions(user)
        assert Permission.ADD_AGENTS in result
        assert Permission.READ_AGENTS not in result  # ADD_AGENTS doesn't grant see-all

    def test_basic_user_does_not_get_ungated_permissions_in_ee(self) -> None:
        global_version.set_ee()
        user = MagicMock()
        user.effective_permissions = ["basic"]
        result = get_effective_permissions(user)
        assert Permission.ADD_AGENTS not in result
        assert result == {
            Permission.BASIC_ACCESS,
            Permission.READ_SEARCH,
            Permission.READ_CHAT,
            Permission.WRITE_CHAT,
            Permission.GENERATE_IMAGE,
            Permission.USE_LLM_GATEWAY,
        }

    def test_admin_unaffected_by_ce_ungating(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["admin"]
        result = get_effective_permissions(user)
        assert result == set(Permission)

    def test_ce_ungated_set_contains_add_agents(self) -> None:
        assert Permission.ADD_AGENTS in CE_UNGATED_PERMISSIONS

    def test_create_tokens_ce_ungated_implied_and_toggleable(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["basic"]
        tokens = {Permission.CREATE_INTEGRATIONS, Permission.CREATE_PLUGINS}
        assert tokens <= get_effective_permissions(user)
        assert tokens <= DEFAULT_GROUP_TOGGLEABLE_PERMISSIONS
        assert tokens <= {p for e in PERMISSION_REGISTRY for p in e.permissions}
        assert {p.value for p in tokens} <= resolve_effective_permissions(
            {Permission.MANAGE_ACTIONS.value, Permission.MANAGE_PLUGINS.value}
        )


class TestRequirePermission:
    def setup_method(self) -> None:
        global_version.set_ee()

    def teardown_method(self) -> None:
        global_version.unset_ee()

    @pytest.mark.asyncio
    async def test_admin_bypass(self) -> None:
        """Admin stored in column should pass any permission check."""
        user = MagicMock()
        user.effective_permissions = ["admin"]

        dep = require_permission(Permission.MANAGE_CONNECTORS)
        result = await dep(request=_request(), user=user)
        assert result is user

    @pytest.mark.asyncio
    async def test_has_required_permission(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["manage:connectors"]

        dep = require_permission(Permission.MANAGE_CONNECTORS)
        result = await dep(request=_request(), user=user)
        assert result is user

    @pytest.mark.asyncio
    async def test_implied_permission_passes(self) -> None:
        """manage:connectors implies read:connectors at read time."""
        user = MagicMock()
        user.effective_permissions = ["manage:connectors"]

        dep = require_permission(Permission.READ_CONNECTORS)
        result = await dep(request=_request(), user=user)
        assert result is user

    @pytest.mark.asyncio
    async def test_missing_permission_raises(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["basic"]

        dep = require_permission(Permission.MANAGE_CONNECTORS)
        with pytest.raises(OnyxError) as exc_info:
            await dep(request=_request(), user=user)
        assert exc_info.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    @pytest.mark.asyncio
    async def test_empty_permissions_fails(self) -> None:
        user = MagicMock()
        user.effective_permissions = []

        dep = require_permission(Permission.BASIC_ACCESS)
        with pytest.raises(OnyxError):
            await dep(request=_request(), user=user)

    @pytest.mark.asyncio
    async def test_pat_scope_within_user_permissions_passes(self) -> None:
        """A scoped PAT may exercise a permission the user holds and the scope covers."""
        user = MagicMock()
        user.effective_permissions = ["basic"]

        dep = require_permission(Permission.READ_SEARCH)
        result = await dep(request=_request([Permission.READ_SEARCH]), user=user)
        assert result is user

    @pytest.mark.asyncio
    async def test_pat_scope_blocks_out_of_scope_permission(self) -> None:
        """A search-scoped PAT is denied a chat-write endpoint even though the user holds it."""
        user = MagicMock()
        user.effective_permissions = ["basic"]

        dep = require_permission(Permission.WRITE_CHAT)
        with pytest.raises(OnyxError) as exc_info:
            await dep(request=_request([Permission.READ_SEARCH]), user=user)
        assert exc_info.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    @pytest.mark.asyncio
    async def test_pat_scope_caps_plugin_creation_past_the_route(self) -> None:
        """Plugin creation checks create:plugins below the route gate, so the
        token cap must reach it there too."""
        user = MagicMock()
        user.effective_permissions = ["basic", "create:plugins"]
        user.is_group_manager = False

        dep = require_permission(Permission.READ_SEARCH)
        await dep(request=_request([Permission.READ_SEARCH]), user=user)
        with pytest.raises(OnyxError, match="permission to add plugins"):
            assert_can_create_plugins(user)

        scopes = [Permission.READ_SEARCH, Permission.CREATE_PLUGINS]
        await dep(request=_request(scopes), user=user)
        assert_can_create_plugins(user)
        await dep(request=_request(None), user=user)
        assert_can_create_plugins(user)

    @pytest.mark.asyncio
    async def test_pat_scope_caps_admin(self) -> None:
        """Token scopes cap even a full admin — a read:admin PAT can't write-admin."""
        user = MagicMock()
        user.effective_permissions = ["admin"]

        dep = require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)
        with pytest.raises(OnyxError):
            await dep(request=_request([Permission.READ_ADMIN]), user=user)

    @pytest.mark.asyncio
    async def test_unrestricted_pat_cannot_exceed_user(self) -> None:
        """Even an unrestricted token can't grant a permission the user lacks (intersection is min)."""
        user = MagicMock()
        user.effective_permissions = ["basic"]

        dep = require_permission(Permission.MANAGE_CONNECTORS)
        with pytest.raises(OnyxError):
            await dep(request=_request(None), user=user)

    @pytest.mark.asyncio
    async def test_pat_scope_closure_applies(self) -> None:
        """A write:chat-scoped token reaches a read:chat route (write:chat implies read:chat)."""
        user = MagicMock()
        user.effective_permissions = ["basic"]

        dep = require_permission(Permission.READ_CHAT)
        result = await dep(request=_request([Permission.WRITE_CHAT]), user=user)
        assert result is user

    @pytest.mark.asyncio
    async def test_craft_sandbox_scope_reaches_generate_image(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["basic"]

        dep = require_permission(Permission.GENERATE_IMAGE)
        result = await dep(request=_request([Permission.CRAFT_SANDBOX]), user=user)
        assert result is user

    @pytest.mark.asyncio
    async def test_search_only_scope_denied_generate_image(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["basic"]

        dep = require_permission(Permission.GENERATE_IMAGE)
        with pytest.raises(OnyxError) as exc_info:
            await dep(request=_request([Permission.READ_SEARCH]), user=user)
        assert exc_info.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    @pytest.mark.asyncio
    async def test_empty_pat_scopes_deny_all(self) -> None:
        """An explicit empty scope set grants nothing — fail-closed."""
        user = MagicMock()
        user.effective_permissions = ["basic"]

        dep = require_permission(Permission.READ_SEARCH)
        with pytest.raises(OnyxError):
            await dep(request=_request([]), user=user)


class TestAnonymousUserPermissions:
    def test_anonymous_user_resolves_to_basic_scopes(self) -> None:
        assert get_effective_permissions(get_anonymous_user()) == {
            Permission.BASIC_ACCESS,
            Permission.READ_SEARCH,
            Permission.READ_CHAT,
            Permission.WRITE_CHAT,
            Permission.GENERATE_IMAGE,
            Permission.USE_LLM_GATEWAY,
        }

    @pytest.mark.asyncio
    async def test_allow_anonymous_admits_anonymous_user(self) -> None:
        anon = get_anonymous_user()
        dep = require_permission(Permission.WRITE_CHAT, allow_anonymous=True)
        assert await dep(request=_request(None), user=anon) is anon

    @pytest.mark.asyncio
    async def test_allow_anonymous_still_caps_scoped_token(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["basic"]
        dep = require_permission(Permission.WRITE_CHAT, allow_anonymous=True)
        with pytest.raises(OnyxError) as exc_info:
            await dep(request=_request([Permission.READ_SEARCH]), user=user)
        assert exc_info.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS


class TestRequirePermissionScope:
    """GATE 1 wiring: allow_scope admits a scoped group manager (cached flag +
    bundle token, no global grant) while the token cap still applies."""

    def setup_method(self) -> None:
        global_version.set_ee()

    def teardown_method(self) -> None:
        global_version.unset_ee()

    def _manager(self) -> MagicMock:
        user = MagicMock()
        user.effective_permissions = ["basic"]  # no global manage token
        user.is_group_manager = True
        return user

    @pytest.mark.asyncio
    async def test_allow_scope_admits_scoped_manager(self) -> None:
        user = self._manager()
        dep = require_permission(Permission.MANAGE_DOCUMENT_SETS, allow_scope=True)
        assert await dep(request=_request(None), user=user) is user

    @pytest.mark.asyncio
    async def test_default_rejects_scoped_manager(self) -> None:
        # allow_scope off (default) → no behavior change; manager lacks the token.
        user = self._manager()
        dep = require_permission(Permission.MANAGE_DOCUMENT_SETS)
        with pytest.raises(OnyxError):
            await dep(request=_request(None), user=user)

    @pytest.mark.asyncio
    async def test_allow_scope_rejects_non_bundle_token(self) -> None:
        user = self._manager()
        dep = require_permission(Permission.MANAGE_LLMS, allow_scope=True)
        with pytest.raises(OnyxError):
            await dep(request=_request(None), user=user)

    @pytest.mark.asyncio
    async def test_allow_scope_rejects_non_manager(self) -> None:
        user = self._manager()
        user.is_group_manager = False
        dep = require_permission(Permission.MANAGE_DOCUMENT_SETS, allow_scope=True)
        with pytest.raises(OnyxError):
            await dep(request=_request(None), user=user)

    @pytest.mark.asyncio
    async def test_allow_scope_still_capped_by_token(self) -> None:
        # Scope would admit, but a read:search-scoped PAT can't reach the token.
        user = self._manager()
        dep = require_permission(Permission.MANAGE_DOCUMENT_SETS, allow_scope=True)
        with pytest.raises(OnyxError):
            await dep(request=_request([Permission.READ_SEARCH]), user=user)


class TestHasPermissionAuthority:
    """has_permission is the single 3-state classifier: GLOBAL / SCOPED / NONE."""

    def setup_method(self) -> None:
        global_version.set_ee()

    def teardown_method(self) -> None:
        global_version.unset_ee()

    def _user(self, perms: list[str], is_manager: bool = False) -> MagicMock:
        user = MagicMock()
        user.effective_permissions = perms
        user.is_group_manager = is_manager
        return user

    def test_global_when_held_outright(self) -> None:
        user = self._user(["manage:document_sets"])
        assert (
            has_permission(user, Permission.MANAGE_DOCUMENT_SETS)
            is PermissionAuthority.GLOBAL
        )

    def test_global_for_admin_on_any_token(self) -> None:
        user = self._user(["admin"])
        assert (
            has_permission(user, Permission.MANAGE_LLMS) is PermissionAuthority.GLOBAL
        )

    def test_scoped_when_manager_holds_only_via_bundle(self) -> None:
        user = self._user(["basic"], is_manager=True)
        assert (
            has_permission(user, Permission.MANAGE_DOCUMENT_SETS)
            is PermissionAuthority.SCOPED
        )

    def test_none_when_manager_but_token_not_in_bundle(self) -> None:
        user = self._user(["basic"], is_manager=True)
        assert has_permission(user, Permission.MANAGE_LLMS) is PermissionAuthority.NONE

    def test_none_when_not_manager_and_not_held(self) -> None:
        user = self._user(["basic"], is_manager=False)
        assert (
            has_permission(user, Permission.MANAGE_DOCUMENT_SETS)
            is PermissionAuthority.NONE
        )

    def test_global_outranks_scoped(self) -> None:
        user = self._user(["manage:document_sets"], is_manager=True)
        assert (
            has_permission(user, Permission.MANAGE_DOCUMENT_SETS)
            is PermissionAuthority.GLOBAL
        )

    def test_has_global_permission_true_only_for_global(self) -> None:
        holder = self._user(["manage:document_sets"])
        assert has_global_permission(holder, Permission.MANAGE_DOCUMENT_SETS) is True
        manager = self._user(["basic"], is_manager=True)
        assert has_global_permission(manager, Permission.MANAGE_DOCUMENT_SETS) is False
        plain = self._user(["basic"])
        assert has_global_permission(plain, Permission.MANAGE_DOCUMENT_SETS) is False


# ---------------------------------------------------------------------------
# API-surface scope registration (pins the spec, not the impl)
# ---------------------------------------------------------------------------


class TestHasExplicitPermission:
    """has_explicit_permission counts a grant of the permission itself, never
    admin rights."""

    def _user(self, perms: list[str]) -> MagicMock:
        user = MagicMock()
        user.effective_permissions = perms
        return user

    def test_true_when_granted(self) -> None:
        user = self._user(["basic", "read:mcp_chat_files"])
        assert has_explicit_permission(user, Permission.READ_MCP_CHAT_FILES)

    @pytest.mark.parametrize("perms", [["admin"], ["basic"], []])
    def test_false_without_the_grant_even_for_admin(self, perms: list[str]) -> None:
        user = self._user(perms)
        assert not has_explicit_permission(user, Permission.READ_MCP_CHAT_FILES)
        if perms == ["admin"]:
            assert has_global_permission(user, Permission.READ_MCP_CHAT_FILES)


class TestApiSurfaceScopeRegistration:
    # Hardcoded spec: the complete implied-only set (4 READ_* capability reads
    # + 6 API-surface scopes). Equality, not subset, so an accidentally
    # over-broad set (a real capability made un-grantable) is also caught.
    EXPECTED_IMPLIED = {
        "read:connectors",
        "read:document_sets",
        "read:agents",
        "read:users",
        "read:user_groups",
        "read:search",
        "read:chat",
        "write:chat",
        "generate:image",
        "use:llm_gateway",
        "read:admin",
    }

    def test_implied_set_matches_spec(self) -> None:
        assert {p.value for p in Permission.IMPLIED} == self.EXPECTED_IMPLIED

    def test_non_toggleable_is_implied_plus_basic_admin_craft_and_plugins(self) -> None:
        # manage:plugins is the curator role — resolved, never granted.
        assert {p.value for p in NON_TOGGLEABLE_PERMISSIONS} == (
            self.EXPECTED_IMPLIED
            | {"basic", "admin", "craft_sandbox", "manage:plugins"}
        )

    def test_implication_edges_match_spec(self) -> None:
        assert IMPLIED_PERMISSIONS["basic"] == {
            "read:search",
            "read:chat",
            "write:chat",
            "generate:image",
            "use:llm_gateway",
        }
        assert IMPLIED_PERMISSIONS["write:chat"] == {"read:chat"}
        # The craft role scope grants company-search and image generation, never
        # the chat surfaces.
        assert IMPLIED_PERMISSIONS["craft_sandbox"] == {
            "read:search",
            "generate:image",
            "use:llm_gateway",
        }


@pytest.mark.usefixtures("enable_ee")
class TestLegacyManageSkillsAlias:
    """manage:skills reads as manage:plugins for one release."""

    def test_old_value_parses_to_manage_plugins(self) -> None:
        assert Permission("manage:skills") is Permission.MANAGE_PLUGINS
        assert parse_permission_values(["manage:skills"]) == [Permission.MANAGE_PLUGINS]

    def test_request_body_accepts_old_value(self) -> None:
        from ee.onyx.server.user_group.models import BulkSetPermissionsRequest

        request = BulkSetPermissionsRequest.model_validate_json(
            '{"permissions": ["manage:skills"]}'
        )
        assert request.permissions == [Permission.MANAGE_PLUGINS]
        assert Permission.MANAGE_PLUGINS in NON_TOGGLEABLE_PERMISSIONS

    def test_user_with_old_value_keeps_access(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["basic", "manage:skills"]
        user.is_group_manager = False
        assert (
            has_permission(user, Permission.MANAGE_PLUGINS)
            is PermissionAuthority.GLOBAL
        )

    @pytest.mark.asyncio
    async def test_token_with_old_scope_keeps_access(self) -> None:
        user = MagicMock()
        user.effective_permissions = ["admin"]
        token_scopes = parse_permission_values(["manage:skills"])

        dep = require_permission(Permission.MANAGE_PLUGINS)
        assert await dep(request=_request(token_scopes), user=user) is user
        with pytest.raises(OnyxError):
            await require_permission(Permission.MANAGE_AGENTS)(
                request=_request(token_scopes), user=user
            )
