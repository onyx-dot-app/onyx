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

function handle(disabled: number[] = []): ToolConfigurationHandle {
  return {
    stateOf: () => null,
    setToolState: jest.fn(),
    toggleToolState: jest.fn(),
    clearPreferredTool: jest.fn(),
    preferredToolId: null,
    preferredAction: null,
    disabledToolIds: [],
    isIntegrationEnabled: (id) => !disabled.includes(id),
    setIntegrationEnabled: jest.fn(),
    allowed: null,
    chatPolicyOf: () => null,
    setChatPolicy: jest.fn(),
    actionPolicies: null,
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
  status: { state: "connected", reason: null },
  access: makeAccess({ state: "on" }),
});
const reports = makeMemberIntegration({ id: 2, name: "Reports API" });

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

test("only connected integrations have chat switches", async () => {
  const configuration = handle([1]);
  const u = user();
  render(
    <ChatIntegrationsPopover
      agentId={8}
      toolConfiguration={configuration}
      catalog={catalog}
      onBrowse={jest.fn()}
    />
  );
  await u.click(screen.getByRole("button", { name: copy.trigger.label }));
  const toggle = await screen.findByRole("switch", {
    name: "Use Linear with this agent",
  });
  expect(toggle).not.toBeChecked();
  expect(screen.getAllByRole("switch")).toHaveLength(1);
  expect(screen.queryByText("Reports API")).not.toBeInTheDocument();
  await u.click(toggle);
  expect(configuration.setIntegrationEnabled).toHaveBeenCalledWith([1], true);
});

test("a Required integration shows on and its switch is locked", async () => {
  const configuration = handle([1]);
  const u = user();
  render(
    <ChatIntegrationsPopover
      agentId={8}
      toolConfiguration={configuration}
      catalog={{
        ...catalog,
        integrations: [
          {
            ...linear,
            access: makeAccess({
              state: "on",
              installation_policy: "REQUIRED",
            }),
          },
        ],
      }}
      onBrowse={jest.fn()}
    />
  );
  await u.click(screen.getByRole("button", { name: copy.trigger.label }));
  const toggle = await screen.findByRole("switch", {
    name: "Use Linear with this agent",
  });
  expect(toggle).toBeChecked();
  expect(toggle).toHaveAttribute("aria-disabled", "true");
  expect(
    screen.getByText(messages.integrations.memberState.switch.required)
  ).toBeVisible();
});

test("says when the agent has no connected integrations", async () => {
  const u = user();
  render(
    <ChatIntegrationsPopover
      agentId={8}
      toolConfiguration={handle()}
      catalog={{ ...catalog, integrationIds: [2], integrations: [reports] }}
      onBrowse={jest.fn()}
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
