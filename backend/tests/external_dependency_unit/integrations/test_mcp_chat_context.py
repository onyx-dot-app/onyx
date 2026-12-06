"""Resources, resource templates, prompts and argument completion of an MCP
server, read through the member routes with the user's own credentials,
against real FastMCP 4 servers."""

import base64
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastmcp import FastMCP
from fastmcp.prompts import Message
from fastmcp.server.dependencies import get_http_headers
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.types import (
    BlobResourceContents,
    Completion,
    CompletionArgument,
    CompletionContext,
    EmbeddedResource,
    GetPromptRequestParams,
    GetPromptResult,
    ImageContent,
    ListPromptsResult,
    ListResourcesResult,
    PaginatedRequestParams,
    Prompt,
    PromptMessage,
    PromptReference,
    Resource,
    ResourceLink,
    ResourceTemplateReference,
    TextContent,
    TextResourceContents,
)
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    PluginInstallationPolicy,
)
from onyx.db.models import Integration, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import ConnectionSecret
from onyx.server.features.integrations import admin_api, api
from onyx.server.features.integrations.models import (
    MCPCompletionRequest,
    MCPPromptRequest,
    MCPResourceReadRequest,
    MCPResourceReadView,
)
from onyx.server.security.models import SSRFProtectionLevel
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
)
from tests.external_dependency_unit.integrations.conftest import add_connection
from tests.external_dependency_unit.integrations.test_mcp_protocol_versions import (
    _serve_in_process,
)
from tests.external_dependency_unit.mcp_test_servers import (
    lowlevel_http_app,
    serve_asgi,
)

PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
    "hKmMIQAAAABJRU5ErkJggg=="
)
COLORS = ["red", "green", "blue"]


@pytest.fixture(autouse=True)
def _allow_loopback() -> Generator[None, None, None]:
    # The test servers listen on loopback, which only Disabled allows.
    with patch(
        "onyx.server.features.mcp.ssrf.get_security_settings",
        return_value=MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED),
    ):
        yield


def _context_server() -> FastMCP:
    # One item on each page, so each list must follow its cursor.
    mcp = FastMCP("Context server", list_page_size=1)

    @mcp.resource("notes://readme", name="readme", mime_type="text/markdown")
    def readme() -> str:
        """The project readme."""
        return "# Readme\nHello."

    @mcp.resource("notes://changelog", name="changelog", mime_type="text/plain")
    def changelog() -> str:
        return "v1: first"

    @mcp.resource("images://pixel", name="pixel", mime_type="image/png")
    def pixel() -> bytes:
        return PIXEL_PNG

    @mcp.resource("whoami://key", name="whoami")
    def whoami() -> str:
        return get_http_headers().get("x-key", "none")

    @mcp.resource("colors://{color}/hex", name="color", mime_type="text/plain")
    def color(color: str) -> str:
        return {"red": "#f00", "green": "#0f0", "blue": "#00f"}.get(color, "?")

    @mcp.resource("hidden://{slug}", name="hidden")
    def hidden(slug: str) -> str:
        return f"hidden {slug}"

    @mcp.resource("search://items{?query,page}", name="search")
    def search(query: str = "", page: str = "1") -> str:
        return f"search {query or '-'} page {page}"

    @mcp.prompt(name="review", description="Review a change.")
    def review(change: str, tone: str = "kind") -> list[Message]:
        return [
            Message(f"Review this change in a {tone} tone: {change}"),
            Message("I will review it.", role="assistant"),
        ]

    @mcp.prompt(name="greet")
    def greet() -> str:
        return "Say hello."

    @mcp.completion
    def complete(
        ref: PromptReference | ResourceTemplateReference,
        argument: CompletionArgument,
        context: CompletionContext | None,
    ) -> Completion | list[str] | None:
        if isinstance(ref, ResourceTemplateReference) and argument.name == "color":
            if argument.value == "*":
                # A total in place of hasMore: more matches than it sends.
                return Completion(values=COLORS[:1], total=len(COLORS))
            return [c for c in COLORS if c.startswith(argument.value)]
        if isinstance(ref, PromptReference) and argument.name == "tone":
            # The other arguments narrow the answer.
            change = (context.arguments or {}).get("change", "") if context else ""
            tones = ["kind", "keen"] if change else ["kind"]
            return [tone for tone in tones if tone.startswith(argument.value)]
        return None

    return mcp


def _resource_only_server() -> FastMCP:
    mcp = FastMCP("Resource-only server")

    @mcp.resource("docs://guide", name="guide", mime_type="text/plain")
    def guide() -> str:
        return "The guide."

    @mcp.resource("docs://blob", name="blob", mime_type="application/octet-stream")
    def blob() -> bytes:
        return b"\x00\x01"

    return mcp


def _no_templates_server() -> Server:
    """Resources and prompts, but no resources/templates/list method."""

    async def list_resources(
        _ctx: ServerRequestContext[Any], _params: PaginatedRequestParams | None
    ) -> ListResourcesResult:
        return ListResourcesResult(resources=[Resource(uri="docs://only", name="only")])

    async def list_prompts(
        _ctx: ServerRequestContext[Any], _params: PaginatedRequestParams | None
    ) -> ListPromptsResult:
        return ListPromptsResult(prompts=[Prompt(name="hello")])

    async def get_prompt(
        _ctx: ServerRequestContext[Any], _params: GetPromptRequestParams
    ) -> GetPromptResult:
        pixel = base64.b64encode(PIXEL_PNG).decode()
        return GetPromptResult(
            description="Mixed content",
            messages=[
                PromptMessage(
                    role="user", content=TextContent(type="text", text="Look:")
                ),
                PromptMessage(
                    role="user",
                    content=ImageContent(
                        type="image", data=pixel, mime_type="image/png"
                    ),
                ),
                PromptMessage(
                    role="assistant",
                    content=EmbeddedResource(
                        type="resource",
                        resource=TextResourceContents(
                            uri="docs://notes.md",
                            mime_type="text/markdown",
                            text="# Notes",
                        ),
                    ),
                ),
                PromptMessage(
                    role="user",
                    content=EmbeddedResource(
                        type="resource",
                        resource=BlobResourceContents(uri="docs://raw", blob=pixel),
                    ),
                ),
                PromptMessage(
                    role="user",
                    content=ResourceLink(
                        type="resource_link",
                        uri="docs://linked",
                        name="linked",
                        title="Linked Doc",
                        mime_type="text/plain",
                    ),
                ),
            ],
        )

    return Server(
        "No templates server",
        on_list_resources=list_resources,
        on_list_prompts=list_prompts,
        on_get_prompt=get_prompt,
    )


@pytest.fixture(scope="module")
def no_templates_server_url() -> Generator[str, None, None]:
    with serve_asgi(lowlevel_http_app(_no_templates_server())) as base_url:
        yield f"{base_url}/mcp"


@pytest.fixture(scope="module")
def context_server_url() -> Generator[str, None, None]:
    yield from _serve_in_process(_context_server())


@pytest.fixture(scope="module")
def resource_only_server_url() -> Generator[str, None, None]:
    yield from _serve_in_process(_resource_only_server())


@pytest.fixture
def integration_ids(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[list[int], None, None]:
    created: list[int] = []
    try:
        yield created
    finally:
        delete_integrations(db_session, created)


def _integration(
    db_session: Session,
    created: list[int],
    server_url: str,
    *,
    published: bool = True,
    owner: User | None = None,
    per_user_key: bool = False,
) -> Integration:
    integration, _ = make_mcp_integration(
        db_session,
        server_url=server_url,
        tools=(),
        auth_mode=(
            IntegrationAuthMode.INDIVIDUAL if per_user_key else IntegrationAuthMode.NONE
        ),
        auth_method=IntegrationAuthMethod.API_KEY if per_user_key else None,
        header_template={"X-Key": "{api_key}"} if per_user_key else None,
    )
    created.append(integration.id)
    # On by default, so the default agent uses it.
    give_access(
        db_session,
        [integration],
        published=published,
        installation_policy=PluginInstallationPolicy.DEFAULT,
        owner_user_id=owner.id if owner else None,
    )
    return integration


def _read(user: User, integration: Integration, **target: str) -> MCPResourceReadView:
    arguments = {
        key.removeprefix("arg_"): value
        for key, value in target.items()
        if key.startswith("arg_")
    }
    return api.read_mcp_context_resource(
        integration.id,
        MCPResourceReadRequest(
            persona_id=DEFAULT_PERSONA_ID,
            uri=target.get("uri"),
            uri_template=target.get("uri_template"),
            arguments=arguments,
        ),
        user,
    )


def test_a_user_lists_reads_and_completes_with_every_page(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    context_server_url: str,
) -> None:
    user = make_test_user("mcp-context-member")
    integration = _integration(db_session, integration_ids, context_server_url)

    view = api.get_mcp_context(integration.id, DEFAULT_PERSONA_ID, user)
    assert view.integration_name == integration.name
    assert sorted(resource.uri for resource in view.resources) == [
        "images://pixel",
        "notes://changelog",
        "notes://readme",
        "whoami://key",
    ]
    readme = next(r for r in view.resources if r.uri == "notes://readme")
    assert (readme.mime_type, readme.description) == (
        "text/markdown",
        "The project readme.",
    )
    templates = {
        template.uri_template: [(v.name, v.required) for v in template.variables]
        for template in view.resource_templates
    }
    # A query variable can be left out.
    assert templates == {
        "colors://{color}/hex": [("color", True)],
        "hidden://{slug}": [("slug", True)],
        "search://items{?query,page}": [("query", False), ("page", False)],
    }
    prompts = {prompt.name: prompt for prompt in view.prompts}
    assert sorted(prompts) == ["greet", "review"]
    assert [(a.name, a.required) for a in prompts["review"].arguments] == [
        ("change", True),
        ("tone", False),
    ]
    assert view.completions

    text = _read(user, integration, uri="notes://readme")
    assert [(c.uri, c.mime_type, c.text) for c in text.contents] == [
        ("notes://readme", "text/markdown", "# Readme\nHello.")
    ]

    binary = _read(user, integration, uri="images://pixel")
    assert binary.contents[0].mime_type == "image/png"
    assert binary.contents[0].text is None
    assert base64.b64decode(binary.contents[0].blob or "") == PIXEL_PNG

    expanded = _read(
        user,
        integration,
        uri_template="colors://{color}/hex",
        arg_color="blue",
    )
    assert expanded.uri == "colors://blue/hex"
    assert expanded.contents[0].text == "#00f"

    assert (
        _read(
            user,
            integration,
            uri_template="search://items{?query,page}",
            arg_query="printer",
        )
        .contents[0]
        .text
        == "search printer page 1"
    )

    # A required variable left empty would read another resource.
    with pytest.raises(OnyxError) as missing:
        _read(user, integration, uri_template="colors://{color}/hex", arg_color="")
    assert missing.value.error_code is OnyxErrorCode.INVALID_INPUT

    # A tool can link to a resource that resources/list does not show.
    linked = _read(user, integration, uri="hidden://from-a-tool")
    assert linked.contents[0].text == "hidden from-a-tool"

    template_values = api.complete_mcp_context_argument(
        integration.id,
        MCPCompletionRequest(
            persona_id=DEFAULT_PERSONA_ID,
            uri_template="colors://{color}/hex",
            argument_name="color",
            value="g",
        ),
        user,
    )
    assert template_values.values == ["green"]
    assert not template_values.has_more

    counted = api.complete_mcp_context_argument(
        integration.id,
        MCPCompletionRequest(
            persona_id=DEFAULT_PERSONA_ID,
            uri_template="colors://{color}/hex",
            argument_name="color",
            value="*",
        ),
        user,
    )
    assert (counted.values, counted.has_more) == (["red"], True)

    def tones(context_arguments: dict[str, str]) -> list[str]:
        return api.complete_mcp_context_argument(
            integration.id,
            MCPCompletionRequest(
                persona_id=DEFAULT_PERSONA_ID,
                prompt_name="review",
                argument_name="tone",
                value="k",
                context_arguments=context_arguments,
            ),
            user,
        ).values

    assert tones({}) == ["kind"]
    assert tones({"change": "fix typo"}) == ["kind", "keen"]


def test_a_prompt_keeps_its_message_roles(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    context_server_url: str,
) -> None:
    user = make_test_user("mcp-context-prompt")
    integration = _integration(db_session, integration_ids, context_server_url)

    result = api.get_mcp_context_prompt(
        integration.id,
        MCPPromptRequest(
            persona_id=DEFAULT_PERSONA_ID,
            name="review",
            arguments={"change": "fix typo", "tone": "keen"},
        ),
        user,
    )
    assert [(m.role, m.type, m.text) for m in result.messages] == [
        ("user", "text", "Review this change in a keen tone: fix typo"),
        ("assistant", "text", "I will review it."),
    ]

    # A missing required argument is a bad request, not a server failure.
    with pytest.raises(OnyxError) as error:
        api.get_mcp_context_prompt(
            integration.id,
            MCPPromptRequest(persona_id=DEFAULT_PERSONA_ID, name="review"),
            user,
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert "Missing required arguments" in error.value.detail


def test_a_resource_only_server_offers_resources_and_no_prompts(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    resource_only_server_url: str,
) -> None:
    user = make_test_user("mcp-context-resource-only")
    integration = _integration(db_session, integration_ids, resource_only_server_url)

    view = api.get_mcp_context(integration.id, DEFAULT_PERSONA_ID, user)
    assert [resource.uri for resource in view.resources] == [
        "docs://guide",
        "docs://blob",
    ]
    assert view.resource_templates == []
    assert view.prompts == []
    assert not view.completions
    assert _read(user, integration, uri="docs://guide").contents[0].text == "The guide."

    # FastMCP answers an unknown resource with invalid params.
    with pytest.raises(OnyxError) as error:
        _read(user, integration, uri="docs://missing")
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    # The server offers no completions.
    with pytest.raises(OnyxError) as error:
        api.complete_mcp_context_argument(
            integration.id,
            MCPCompletionRequest(
                persona_id=DEFAULT_PERSONA_ID,
                uri_template="docs://{name}",
                argument_name="name",
                value="g",
            ),
            user,
        )
    assert error.value.error_code is OnyxErrorCode.NOT_FOUND

    # Untyped bytes get a name with an extension.
    [blob] = _read(user, integration, uri="docs://blob").contents
    assert (blob.mime_type, blob.file_name) == ("application/octet-stream", "blob.bin")


def test_onyxs_own_ssrf_block_is_not_the_servers_error(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    resource_only_server_url: str,
) -> None:
    user = make_test_user("mcp-context-ssrf")
    integration = _integration(db_session, integration_ids, resource_only_server_url)

    with (
        patch(
            "onyx.server.features.mcp.ssrf.get_security_settings",
            return_value=MagicMock(
                ssrf_protection_level=SSRFProtectionLevel.VALIDATE_ALL
            ),
        ),
        pytest.raises(OnyxError) as error,
    ):
        _read(user, integration, uri="docs://guide")

    assert error.value.error_code is OnyxErrorCode.UNAUTHORIZED
    assert error.value.detail.startswith(
        f"Onyx blocked the connection to {integration.name}: "
    )


def test_a_server_without_a_template_list_still_lists_the_rest(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    no_templates_server_url: str,
) -> None:
    user = make_test_user("mcp-context-no-templates")
    integration = _integration(db_session, integration_ids, no_templates_server_url)

    view = api.get_mcp_context(integration.id, DEFAULT_PERSONA_ID, user)
    assert [resource.uri for resource in view.resources] == ["docs://only"]
    assert view.resource_templates == []
    assert [prompt.name for prompt in view.prompts] == ["hello"]


def test_a_prompt_keeps_each_content_type(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    no_templates_server_url: str,
) -> None:
    user = make_test_user("mcp-context-prompt-content")
    integration = _integration(db_session, integration_ids, no_templates_server_url)
    request = MCPPromptRequest(persona_id=DEFAULT_PERSONA_ID, name="hello")

    result = api.get_mcp_context_prompt(integration.id, request, user)
    assert result.description == "Mixed content"
    assert [
        (m.role, m.type, m.file_name, m.mime_type, m.uri) for m in result.messages
    ] == [
        ("user", "text", None, None, None),
        ("user", "file", "hello-2.png", "image/png", None),
        ("assistant", "file", "notes.md", "text/markdown", "docs://notes.md"),
        ("user", "file", "raw.bin", None, "docs://raw"),
        ("user", "resource_link", None, "text/plain", "docs://linked"),
    ]
    image, notes, raw, link = result.messages[1:]
    assert base64.b64decode(image.data or "") == PIXEL_PNG
    assert (notes.text, notes.data) == ("# Notes", None)
    assert base64.b64decode(raw.data or "") == PIXEL_PNG
    assert link.name == "Linked Doc"

    # Names and URIs count toward the size bound, not only the data.
    with patch("onyx.integrations.mcp_context.MAX_MCP_CONTEXT_BYTES", 200):
        with pytest.raises(OnyxError) as error:
            api.get_mcp_context_prompt(integration.id, request, user)
    assert error.value.error_code is OnyxErrorCode.PAYLOAD_TOO_LARGE
    with patch("onyx.integrations.mcp_context.MAX_MCP_CONTEXT_PARTS", 4):
        with pytest.raises(OnyxError) as error:
            api.get_mcp_context_prompt(integration.id, request, user)
    assert error.value.error_code is OnyxErrorCode.PAYLOAD_TOO_LARGE


def test_a_listing_above_the_bounds_is_refused(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    context_server_url: str,
) -> None:
    user = make_test_user("mcp-context-big-listing")
    integration = _integration(db_session, integration_ids, context_server_url)

    for name, bound in (("MAX_MCP_CONTEXT_ITEMS", 3), ("MAX_MCP_CONTEXT_BYTES", 500)):
        with patch(f"onyx.integrations.mcp_context.{name}", bound):
            with pytest.raises(OnyxError) as error:
                api.get_mcp_context(integration.id, DEFAULT_PERSONA_ID, user)
        assert error.value.error_code is OnyxErrorCode.PAYLOAD_TOO_LARGE


def test_each_user_reads_with_their_own_key(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    context_server_url: str,
) -> None:
    alice, bob, carol = (
        make_test_user(name) for name in ("ctx-alice", "ctx-bob", "ctx-carol")
    )
    integration = _integration(
        db_session, integration_ids, context_server_url, per_user_key=True
    )
    for owner, key in ((alice, "alice-key"), (bob, "bob-key")):
        add_connection(
            db_session, integration, owner.id, ConnectionSecret(fields={"api_key": key})
        )

    assert _read(alice, integration, uri="whoami://key").contents[0].text == (
        "alice-key"
    )
    assert _read(bob, integration, uri="whoami://key").contents[0].text == ("bob-key")
    # A user with no key of their own is never sent another user's key.
    with pytest.raises(OnyxError) as error:
        _read(carol, integration, uri="whoami://key")
    assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID


def test_a_user_without_access_cannot_reach_the_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    context_server_url: str,
) -> None:
    owner = make_test_user("mcp-context-owner")
    outsider = make_test_user("mcp-context-outsider")
    integration = _integration(
        db_session,
        integration_ids,
        context_server_url,
        published=False,
        owner=owner,
    )

    for call in (
        lambda: api.get_mcp_context(integration.id, DEFAULT_PERSONA_ID, outsider),
        lambda: _read(outsider, integration, uri="notes://readme"),
        lambda: api.get_mcp_context_prompt(
            integration.id,
            MCPPromptRequest(persona_id=DEFAULT_PERSONA_ID, name="greet"),
            outsider,
        ),
        lambda: api.complete_mcp_context_argument(
            integration.id,
            MCPCompletionRequest(
                persona_id=DEFAULT_PERSONA_ID,
                prompt_name="review",
                argument_name="tone",
            ),
            outsider,
        ),
    ):
        with pytest.raises(OnyxError) as error:
            call()
        assert error.value.error_code is OnyxErrorCode.NOT_FOUND

    # A disabled integration is closed to its owner too.
    integration.enabled = False
    db_session.commit()
    with pytest.raises(OnyxError) as error:
        api.get_mcp_context(integration.id, DEFAULT_PERSONA_ID, owner)
    assert error.value.error_code is OnyxErrorCode.NOT_FOUND


def test_a_resource_above_the_size_bound_is_refused(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    context_server_url: str,
) -> None:
    user = make_test_user("mcp-context-large")
    integration = _integration(db_session, integration_ids, context_server_url)

    with patch("onyx.integrations.mcp_context.MAX_MCP_CONTEXT_BYTES", 10):
        assert _read(user, integration, uri="notes://changelog")
        with pytest.raises(OnyxError) as error:
            _read(user, integration, uri="notes://readme")
    assert error.value.error_code is OnyxErrorCode.PAYLOAD_TOO_LARGE


def test_the_integration_page_lists_what_a_server_offers(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    context_server_url: str,
    resource_only_server_url: str,
) -> None:
    """The page reads the server without an agent: the member with their
    own access, the manager with the refresh credential."""
    member = make_test_user("mcp-capabilities-member")
    admin = make_test_user("mcp-capabilities-admin", is_admin=True)
    integration = _integration(db_session, integration_ids, context_server_url)
    resource_only = _integration(db_session, integration_ids, resource_only_server_url)

    for view in (
        api.get_mcp_capabilities(integration.id, member),
        admin_api.get_admin_mcp_capabilities(integration.id, admin),
    ):
        assert view.integration_name == integration.name
        assert len(view.resources) == 4
        assert {t.name for t in view.resource_templates} == {
            "color",
            "hidden",
            "search",
        }
        assert {p.name for p in view.prompts} == {"review", "greet"}
        assert view.completions
        assert view.protocol_version is not None

    # A server with resources and no tools or prompts.
    view = api.get_mcp_capabilities(resource_only.id, member)
    assert [resource.uri for resource in view.resources] == [
        "docs://guide",
        "docs://blob",
    ]
    assert (view.resource_templates, view.prompts) == ([], [])


def test_the_integration_page_keeps_access_and_credentials(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    context_server_url: str,
) -> None:
    owner = make_test_user("mcp-capabilities-owner")
    outsider = make_test_user("mcp-capabilities-outsider")
    private = _integration(
        db_session,
        integration_ids,
        context_server_url,
        published=False,
        owner=owner,
    )
    per_user = _integration(
        db_session, integration_ids, context_server_url, per_user_key=True
    )
    add_connection(
        db_session, per_user, owner.id, ConnectionSecret(fields={"api_key": "k"})
    )

    assert api.get_mcp_capabilities(private.id, owner).prompts
    # A member without access does not learn that the integration exists.
    with pytest.raises(OnyxError) as error:
        api.get_mcp_capabilities(private.id, outsider)
    assert error.value.error_code is OnyxErrorCode.NOT_FOUND
    # A member reads with their own key, never another member's.
    assert api.get_mcp_capabilities(per_user.id, owner).resources
    with pytest.raises(OnyxError) as error:
        api.get_mcp_capabilities(per_user.id, outsider)
    assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
    # An integration that is off is closed to members, but its admin page
    # still reads it.
    admin = make_test_user("mcp-capabilities-off-admin", is_admin=True)
    private.enabled = False
    db_session.commit()
    with pytest.raises(OnyxError) as error:
        api.get_mcp_capabilities(private.id, owner)
    assert error.value.error_code is OnyxErrorCode.NOT_FOUND
    assert admin_api.get_admin_mcp_capabilities(private.id, admin).prompts
    # A member cannot use a manager's route.
    with pytest.raises(OnyxError) as error:
        admin_api.get_admin_mcp_capabilities(private.id, outsider)
    assert error.value.error_code in (
        OnyxErrorCode.NOT_FOUND,
        OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
    )


def test_an_integration_that_is_off_is_read_only_by_its_managers(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    context_server_url: str,
) -> None:
    """The admin page reads an integration that is off only for a user who
    manages it, as the action refresh does."""
    admin = make_test_user("mcp-capabilities-off-org-admin", is_admin=True)
    scoped = make_test_user("mcp-capabilities-off-scoped")
    scoped.is_group_manager = True
    db_session.commit()
    shared = _integration(db_session, integration_ids, context_server_url)
    own = _integration(
        db_session,
        integration_ids,
        context_server_url,
        published=False,
        owner=scoped,
    )
    shared.enabled = False
    own.enabled = False
    db_session.commit()

    # The scoped manager can view the shared integration, but not manage it.
    with pytest.raises(OnyxError) as error:
        admin_api.get_admin_mcp_capabilities(shared.id, scoped)
    assert error.value.error_code is OnyxErrorCode.NOT_FOUND
    assert admin_api.get_admin_mcp_capabilities(shared.id, admin).prompts
    # It manages its own private integration.
    assert admin_api.get_admin_mcp_capabilities(own.id, scoped).prompts


def _revoking_app(mcp: FastMCP) -> Any:
    """The server's app, which answers 401 to the key ``revoked``."""
    app = mcp.http_app(path="/mcp")

    async def guarded(scope: Any, receive: Any, send: Any) -> None:
        headers = dict(scope.get("headers") or [])
        if scope["type"] == "http" and headers.get(b"x-key") == b"revoked":
            await send({"type": "http.response.start", "status": 401, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        await app(scope, receive, send)

    return guarded


def test_a_refused_sign_in_needs_a_reconnect(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
) -> None:
    user = make_test_user("mcp-context-revoked")
    with serve_asgi(_revoking_app(_resource_only_server())) as base_url:
        integration = _integration(
            db_session, integration_ids, f"{base_url}/mcp", per_user_key=True
        )
        connection = add_connection(
            db_session,
            integration,
            user.id,
            ConnectionSecret(fields={"api_key": "revoked"}),
        )

        # The listing is a GET, which writes nothing.
        with pytest.raises(OnyxError) as error:
            api.get_mcp_context(integration.id, DEFAULT_PERSONA_ID, user)
        assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
        db_session.refresh(connection)
        assert connection.status is IntegrationConnectionStatus.CONNECTED

        with pytest.raises(OnyxError) as error:
            _read(user, integration, uri="docs://guide")

    assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
    db_session.refresh(connection)
    assert connection.status is IntegrationConnectionStatus.NEEDS_RECONNECT


def test_a_blob_at_the_size_bound_is_read(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    resource_only_server_url: str,
) -> None:
    """Base64 padding is not content: two bytes ("AAE=") fit a 2-byte bound."""
    user = make_test_user("mcp-context-padding")
    integration = _integration(db_session, integration_ids, resource_only_server_url)

    with patch("onyx.integrations.mcp_context.MAX_MCP_CONTEXT_BYTES", 2):
        [blob] = _read(user, integration, uri="docs://blob").contents
    assert blob.blob == "AAE="


def test_suggestions_are_bounded_in_bytes(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
    context_server_url: str,
) -> None:
    user = make_test_user("mcp-context-completion-bytes")
    integration = _integration(db_session, integration_ids, context_server_url)

    with patch("onyx.integrations.mcp_context.MAX_COMPLETION_BYTES", 7):
        view = api.complete_mcp_context_argument(
            integration.id,
            MCPCompletionRequest(
                persona_id=DEFAULT_PERSONA_ID,
                uri_template="colors://{color}/hex",
                argument_name="color",
                value="",
            ),
            user,
        )
    # "red" fits in 7 bytes; "red" and "green" (8 bytes) do not.
    assert (view.values, view.has_more) == (["red"], True)


def test_a_rate_limited_server_asks_to_try_again(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
) -> None:
    async def too_many(scope: Any, receive: Any, send: Any) -> None:  # noqa: ARG001
        await send({"type": "http.response.start", "status": 429, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    user = make_test_user("mcp-context-rate-limited")
    with serve_asgi(too_many) as base_url:
        integration = _integration(db_session, integration_ids, f"{base_url}/mcp")
        with pytest.raises(OnyxError) as error:
            _read(user, integration, uri="docs://guide")

    assert error.value.error_code is OnyxErrorCode.RATE_LIMITED
