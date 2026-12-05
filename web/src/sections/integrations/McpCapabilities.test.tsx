import { render, screen, setupUser } from "@tests/setup/test-utils";
import { makeAction, mockFetch } from "@tests/setup/integrationTestUtils";
import { makeMemberAction } from "@tests/setup/memberIntegrationTestUtils";
import { markdown } from "@opal/utils";
import McpCapabilities from "@/sections/integrations/McpCapabilities";
import type { McpContext } from "@/lib/integrations/types";

const MEMBER_URL = "/api/integrations/7/mcp-capabilities";
const ADMIN_URL = "/api/admin/integrations/7/mcp-capabilities";

function context(overrides: Partial<McpContext> = {}): McpContext {
  return {
    integration_id: 7,
    integration_name: "Everything",
    resources: [],
    resource_templates: [],
    prompts: [],
    completions: false,
    protocol_version: "2026-07-28",
    ...overrides,
  };
}

// The saved tools: one for the admin, three for the member. The member
// cannot use a tool that the admin or the member blocked, so it does not
// count.
const TOOL_ROUTES = {
  "/api/admin/integrations/7/actions": {
    default_policy: null,
    actions: [makeAction()],
  },
  "/api/action-policies/integration/7": {
    users_can_save_always_allow: false,
    actions: [
      makeMemberAction({ key: "a" }),
      makeMemberAction({ key: "b" }),
      makeMemberAction({ key: "c" }),
      makeMemberAction({ key: "d", effective_admin_policy: "blocked" }),
      makeMemberAction({ key: "e", user_policy: "blocked" }),
    ],
  },
};

function mockServer(routes: Parameters<typeof mockFetch>[0]) {
  return mockFetch({ ...TOOL_ROUTES, ...routes });
}

function capabilities(
  scope: "admin" | "member" = "member",
  version = "v1",
  inChatMenu = true
) {
  return (
    <McpCapabilities
      integrationId={7}
      serverName="Everything"
      scope={scope}
      version={version}
      inChatMenu={inChatMenu}
    />
  );
}

function show(scope: "admin" | "member" = "member", inChatMenu = true) {
  return render(capabilities(scope, "v1", inChatMenu));
}

afterEach(() => jest.restoreAllMocks());

test("lists what the server offers with counts and the protocol version", async () => {
  mockServer({
    [MEMBER_URL]: context({
      resources: [
        {
          uri: "test://static/resource/1",
          name: "resource-1",
          title: "Resource 1",
          description: "A plain text resource",
          mime_type: "text/plain",
          size: null,
        },
      ],
      resource_templates: [
        {
          uri_template: "test://static/resource/{id}",
          name: "static-resource",
          title: null,
          description: null,
          mime_type: null,
          variables: [{ name: "id", required: true }],
        },
      ],
      prompts: [
        {
          name: "complex_prompt",
          title: null,
          description: "A prompt with arguments",
          arguments: [
            {
              name: "temperature",
              title: null,
              description: null,
              required: true,
            },
            { name: "style", title: null, description: null, required: false },
          ],
        },
      ],
    }),
  });
  show();

  expect(await screen.findByText("3 tools")).toBeInTheDocument();
  expect(screen.getByText("1 resource")).toBeInTheDocument();
  expect(screen.getByText("1 resource template")).toBeInTheDocument();
  expect(screen.getByText("1 prompt")).toBeInTheDocument();
  expect(screen.getByText("MCP 2026-07-28")).toBeInTheDocument();
  // The chat entry point is named on the page.
  expect(
    screen.getByText(/click the paperclip, then Add from Everything/)
  ).toBeInTheDocument();
  expect(screen.getByText("Resource 1")).toBeInTheDocument();
  expect(screen.getByText("test://static/resource/1")).toBeInTheDocument();
  // A template without a title shows its name.
  expect(screen.getByText("static-resource")).toBeInTheDocument();
  // Optional prompt arguments carry a question mark.
  expect(screen.getByText("temperature, style?")).toBeInTheDocument();
});

test("a server with only tools says it has no resources or prompts", async () => {
  mockServer({ [ADMIN_URL]: context() });
  show("admin");

  expect(
    await screen.findByText("Everything has no resources or prompts.")
  ).toBeInTheDocument();
  expect(screen.getByText("1 tool")).toBeInTheDocument();
  expect(screen.queryByText(/Add from Everything/)).not.toBeInTheDocument();
});

test("long lists collapse until the user shows all", async () => {
  const resources = Array.from({ length: 10 }, (_, index) => ({
    uri: `test://r/${index}`,
    name: `resource-${index}`,
    title: null,
    description: null,
    mime_type: null,
    size: null,
  }));
  mockServer({ [MEMBER_URL]: context({ resources }) });
  show();

  expect(await screen.findByText("resource-7")).toBeInTheDocument();
  expect(screen.queryByText("resource-8")).not.toBeInTheDocument();
  await setupUser().click(screen.getByRole("button", { name: "Show All 10" }));
  expect(screen.getByText("resource-9")).toBeInTheDocument();
});

test("a missing connection asks the user to connect", async () => {
  mockServer({
    [MEMBER_URL]: new Response(
      JSON.stringify({
        error_code: "CREDENTIAL_INVALID",
        detail: "Everything is not connected: Sign in first.",
      }),
      { status: 401 }
    ),
  });
  show();

  expect(
    await screen.findByText("Connect Everything to see what it offers")
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Try Again" })
  ).not.toBeInTheDocument();
});

test("a server error shows the reason and retries", async () => {
  let calls = 0;
  mockServer({
    [MEMBER_URL]: () => {
      calls += 1;
      return calls === 1
        ? new Response(
            JSON.stringify({
              error_code: "BAD_GATEWAY",
              detail: "Onyx could not reach Everything.",
            }),
            { status: 502 }
          )
        : context();
    },
  });
  show();

  expect(
    await screen.findByText("Could not load what Everything offers")
  ).toBeInTheDocument();
  expect(
    screen.getByText("Onyx could not reach Everything.")
  ).toBeInTheDocument();
  await setupUser().click(screen.getByRole("button", { name: "Try Again" }));
  expect(
    await screen.findByText("Everything has no resources or prompts.")
  ).toBeInTheDocument();
});

test("a changed server or connection reads the server again", async () => {
  let calls = 0;
  mockServer({
    [MEMBER_URL]: () => {
      calls += 1;
      return calls === 1
        ? context()
        : context({
            prompts: [
              { name: "greet", title: null, description: null, arguments: [] },
            ],
          });
    },
  });
  const { rerender } = show();
  expect(
    await screen.findByText("Everything has no resources or prompts.")
  ).toBeInTheDocument();

  // The page's server URL or connection state changed.
  rerender(capabilities("member", "v2"));
  expect(await screen.findByText("greet")).toBeInTheDocument();
  expect(calls).toBe(2);
});

test("a formatted connect description renders as markdown", async () => {
  mockServer({
    [MEMBER_URL]: new Response(
      JSON.stringify({ error_code: "CREDENTIAL_INVALID", detail: "x" }),
      { status: 401 }
    ),
  });
  render(
    <McpCapabilities
      integrationId={7}
      serverName="Everything"
      scope="member"
      version="v1"
      connectDescription={markdown("Ask **your admin**.")}
    />
  );
  expect(await screen.findByText("your admin")).toBeInTheDocument();
});

test("the chat hint shows only for a server in the paperclip menu", async () => {
  mockServer({
    [MEMBER_URL]: context({
      resources: [
        {
          uri: "test://static/resource/1",
          name: "resource-1",
          title: "Resource 1",
          description: null,
          mime_type: "text/plain",
          size: null,
        },
      ],
    }),
  });
  show("member", false);

  expect(await screen.findByText("Resource 1")).toBeInTheDocument();
  expect(screen.queryByText(/Add from Everything/)).not.toBeInTheDocument();
});
