import { render, screen } from "@tests/setup/test-utils";
import ToolHooksSection from "@/sections/agents/ToolHooksSection";
import type { PluginToolHook } from "@/lib/agents/toolHooks";
import type { AgentIntegrationLink } from "@/lib/agents/types";
import type { AgentCatalogIntegration } from "@/lib/integrations/types";
import { makeAction, mockFetch } from "@tests/setup/integrationTestUtils";

const mockUser = { isAdmin: true };
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => mockUser,
}));

const AGENT_ID = 4;

const visitors: AgentCatalogIntegration = {
  id: 7,
  name: "Visitors",
  description: null,
  kind: "mcp",
  shape: "mcp_server",
  users_can_save_always_allow: true,
  actions: [
    makeAction({
      key: "get_visitor",
      display_name: "Get visitor",
      argument_names: ["fields", "visitorId"],
    }),
  ],
};

const link: AgentIntegrationLink = {
  integration_id: 7,
  integration_name: "Visitors",
  action_settings: {},
};

const pluginHook: PluginToolHook = {
  plugin_id: "11111111-1111-4111-8111-111111111111",
  plugin_name: "visitor-kit",
  integration_id: 7,
  action_key: "get_visitor",
  script: 'visitor = "7"\n',
  sets_arguments: ["visitorId"],
  reads_headers: ["x-visitor-id"],
};

function mockHooks(pluginHooks: PluginToolHook[]) {
  mockFetch({
    [`/api/persona/${AGENT_ID}/tool-hooks`]: [],
    [`/api/persona/${AGENT_ID}/plugin-tool-hooks`]: pluginHooks,
    "/api/integrations/agent-catalog": [visitors],
  });
}

afterEach(() => {
  jest.restoreAllMocks();
  mockUser.isAdmin = true;
});

describe("ToolHooksSection plugin hooks", () => {
  it("shows a hook of a plugin with its script and no controls to change it", async () => {
    mockHooks([pluginHook]);
    render(<ToolHooksSection agentId={AGENT_ID} integrations={[link]} />);

    expect(await screen.findByText("Visitors · Get visitor")).toBeVisible();
    expect(
      screen.getByText(/^From the plugin visitor-kit\. It runs before/)
    ).toBeVisible();
    expect(screen.getByText("Sets: visitorId")).toBeVisible();
    expect(screen.getByText("Reads the headers: x-visitor-id")).toBeVisible();
    expect(screen.getByText('visitor = "7"')).toBeVisible();
    // The plugin owns the hook: the editor has no field or button for it.
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Delete" })
    ).not.toBeInTheDocument();
  });

  it("shows the section to a user who is not an admin when a plugin has a hook", async () => {
    mockUser.isAdmin = false;
    mockHooks([pluginHook]);
    render(<ToolHooksSection agentId={AGENT_ID} integrations={[link]} />);

    expect(await screen.findByText("Visitors · Get visitor")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Add hook" })
    ).not.toBeInTheDocument();
  });
});
