import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { act, render, screen, setupUser } from "@tests/setup/test-utils";
import ChatIntegrationsPopover from "@/sections/plugins/ChatIntegrationsPopover";
import messages from "@/i18n/messages/en.json";
import type { AgentChatIntegrations } from "@/lib/integrations/hooks";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

const copy = messages.plugins.chat.popover;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app",
}));
jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({ chat: () => "chat-1", project: () => null }),
}));

function handle(): ToolConfigurationHandle {
  return {
    stateOf: () => null,
    setToolState: jest.fn(),
    toggleToolState: jest.fn(),
    clearPreferredTool: jest.fn(),
    preferredToolId: null,
    preferredAction: null,
    disabledToolIds: [],
    isIntegrationEnabled: () => true,
    allowed: null,
    approvalMode: "default",
    setApprovalMode: jest.fn(),
    ready: true,
    optionsLoaded: true,
    filters: {
      selectedSources: null,
      documentSets: [],
      tags: [],
      timeRange: null,
    },
    setFilters: jest.fn(),
    handOffTo: jest.fn(),
    handOffToNewChatWith: jest.fn(),
  };
}

const linear = makeMemberIntegration({
  status: {
    state: "connected",
    reason: null,
    uses_organization_connection: false,
  },
  access: makeAccess({ state: "connected", reason: null }),
});
const reports = makeMemberIntegration({ id: 2, name: "Reports API" });
// Off in the default chat: the server still gives it to a custom agent.
const github = makeMemberIntegration({
  id: 3,
  name: "GitHub",
  status: {
    state: "connected",
    reason: null,
    uses_organization_connection: false,
  },
  access: makeAccess({ reason: "turned_off", user_enabled: false }),
});

const catalog: AgentChatIntegrations = {
  integrationIds: [1, 2],
  integrations: [linear, reports],
  isLoading: false,
  error: undefined,
  refresh: jest.fn(),
};

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

test("lists the connected integrations, with no switch", async () => {
  const u = user();
  render(
    <ChatIntegrationsPopover
      agentId={8}
      toolConfiguration={handle()}
      catalog={catalog}
      onBrowse={jest.fn()}
      onPick={jest.fn()}
    />
  );
  await u.click(screen.getByRole("button", { name: copy.trigger.label }));
  expect(await screen.findByText("Linear")).toBeVisible();
  expect(screen.queryByText("Reports API")).not.toBeInTheDocument();
  expect(screen.queryByRole("switch")).not.toBeInTheDocument();
});

test("lists an agent's integration with working credentials that is off in the default chat", async () => {
  const u = user();
  render(
    <ChatIntegrationsPopover
      agentId={8}
      toolConfiguration={handle()}
      catalog={{ ...catalog, integrationIds: [3], integrations: [github] }}
      onBrowse={jest.fn()}
      onPick={jest.fn()}
    />
  );
  await u.click(screen.getByRole("button", { name: copy.trigger.label }));
  expect(await screen.findByText("GitHub")).toBeVisible();
});

test("tells two integrations from one catalog entry apart by the products that are on", async () => {
  const u = user();
  const connected = {
    status: {
      state: "connected",
      reason: null,
      uses_organization_connection: false,
    },
    access: makeAccess({ state: "connected", reason: null }),
    catalog_key: "google_workspace",
    server_url: null,
  } as const;
  const mail = makeMemberIntegration({
    ...connected,
    id: 4,
    name: "Google Workspace",
    description: "Gmail",
    products: [{ key: "gmail", name: "Gmail" }],
  });
  const files = makeMemberIntegration({
    ...connected,
    id: 5,
    name: "Google Workspace",
    description: "Drive, Docs",
    products: [
      { key: "drive", name: "Drive" },
      { key: "docs", name: "Docs" },
    ],
  });
  render(
    <ChatIntegrationsPopover
      agentId={8}
      toolConfiguration={handle()}
      catalog={{
        ...catalog,
        integrationIds: [4, 5],
        integrations: [mail, files],
      }}
      onBrowse={jest.fn()}
      onPick={jest.fn()}
    />
  );
  await u.click(screen.getByRole("button", { name: copy.trigger.label }));
  expect(await screen.findByText("Gmail")).toBeVisible();
  expect(screen.getByText("Drive, Docs")).toBeVisible();
});

test("a click on a row picks the integration and closes the menu", async () => {
  const onPick = jest.fn();
  const u = user();
  render(
    <ChatIntegrationsPopover
      agentId={8}
      toolConfiguration={handle()}
      catalog={catalog}
      onBrowse={jest.fn()}
      onPick={onPick}
    />
  );
  await u.click(screen.getByRole("button", { name: copy.trigger.label }));
  await u.click(await screen.findByRole("button", { name: /Linear/ }));
  expect(onPick).toHaveBeenCalledWith(linear);
  expect(screen.queryByText("Linear")).not.toBeInTheDocument();
});

test("says when the agent has no connected integrations", async () => {
  const u = user();
  render(
    <ChatIntegrationsPopover
      agentId={8}
      toolConfiguration={handle()}
      catalog={{ ...catalog, integrationIds: [2], integrations: [reports] }}
      onBrowse={jest.fn()}
      onPick={jest.fn()}
    />
  );
  await u.click(screen.getByRole("button", { name: copy.trigger.label }));
  expect(await screen.findByText(copy.empty)).toBeVisible();
});

test("hover preserves Actions search focus until explicit activation", async () => {
  jest.useFakeTimers();
  try {
    const u = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
      advanceTimers: jest.advanceTimersByTime,
    });
    render(
      <>
        <input aria-label="Search actions" />
        <ChatIntegrationsPopover
          agentId={8}
          toolConfiguration={handle()}
          catalog={catalog}
          onBrowse={jest.fn()}
          onPick={jest.fn()}
        />
      </>
    );
    const actionsSearch = screen.getByRole("textbox", {
      name: "Search actions",
    });
    const trigger = screen.getByRole("button", { name: copy.trigger.label });
    await u.click(actionsSearch);
    await u.hover(trigger);
    const integrationSearch = await screen.findByRole("searchbox", {
      name: copy.search.placeholder,
    });
    expect(actionsSearch).toHaveFocus();
    await u.click(trigger);
    expect(integrationSearch).toHaveFocus();

    await u.hover(actionsSearch);
    act(() => jest.advanceTimersByTime(250));
    expect(integrationSearch).toBeVisible();
    expect(integrationSearch).toHaveFocus();
  } finally {
    jest.useRealTimers();
  }
});
