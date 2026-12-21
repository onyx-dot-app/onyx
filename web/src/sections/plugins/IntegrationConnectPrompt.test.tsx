import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import IntegrationConnectModal from "@/sections/plugins/IntegrationConnectModal";
import IntegrationConnectPrompt from "@/sections/plugins/IntegrationConnectPrompt";
import messages from "@/i18n/messages/en.json";
import type { MemberIntegration } from "@/lib/integrations/types";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import { withChatAccess } from "@/lib/integrations/chat";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

const copy = messages.plugins.chat.connectPrompt;
let mockIntegrations: MemberIntegration[] = [];
const mockRefresh = jest.fn(() => Promise.resolve());

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app",
  useSearchParams: () => new URLSearchParams("chatId=chat-1"),
}));
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  loadPage: jest.fn(),
}));
jest.mock("@/lib/integrations/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/integrations/hooks")>(
    "@/lib/integrations/hooks"
  ),
  useAgentChatIntegrations: () => ({
    integrationIds: mockIntegrations.map((integration) => integration.id),
    integrations: mockIntegrations.map(withChatAccess),
    isLoading: false,
    error: undefined,
    refresh: mockRefresh,
  }),
}));

const linear = makeMemberIntegration();
const reports = makeMemberIntegration({
  id: 2,
  name: "Reports API",
  status: {
    state: "needs_reconnect",
    reason: null,
    uses_organization_connection: false,
  },
  access: makeAccess({ reason: "sign_in_settings_changed" }),
});
const shared = makeMemberIntegration({
  id: 3,
  name: "Shared app",
  access: makeAccess({ state: "not_available", reason: "not_set_up" }),
});

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

beforeEach(() => {
  mockIntegrations = [linear, shared, reports];
});
afterEach(() => {
  jest.restoreAllMocks();
  mockRefresh.mockClear();
});

test("lists the integrations that are on and not connected", async () => {
  render(
    <IntegrationConnectPrompt
      agentId={8}
      toolConfiguration={{ ready: true, isIntegrationEnabled: () => true }}
    />
  );
  const trigger = screen.getByRole("button", {
    name: "2 integrations not connected",
  });
  await user().click(trigger);
  const dialog = await screen.findByRole("dialog");
  expect(
    within(dialog).getByRole("button", { name: "Connect Linear" })
  ).toBeVisible();
  expect(
    within(dialog).getByRole("button", { name: "Reconnect Reports API" })
  ).toBeVisible();
  expect(
    within(dialog).getByText("The sign-in settings changed.")
  ).toBeVisible();
  expect(within(dialog).queryByText("Shared app")).not.toBeInTheDocument();
  expect(within(dialog).getByText(copy.hint)).toBeVisible();
});

test("an agent's integration follows its sign-in, not the user's on/off choice", async () => {
  // Another agent than the default one uses its linked integrations whatever
  // the user's choice, so the server lists these.
  mockIntegrations = [
    makeMemberIntegration({
      id: 4,
      name: "Docs",
      access: makeAccess({
        reason: "turned_off",
        user_choice: false,
        user_enabled: false,
      }),
    }),
    makeMemberIntegration({
      id: 5,
      name: "Wiki",
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ user_choice: null, user_enabled: false }),
    }),
  ];
  render(
    <IntegrationConnectPrompt
      agentId={8}
      toolConfiguration={{ ready: true, isIntegrationEnabled: () => true }}
    />
  );
  await user().click(
    screen.getByRole("button", { name: "1 integration not connected" })
  );
  const dialog = await screen.findByRole("dialog");
  expect(
    within(dialog).getByRole("button", { name: "Connect Docs" })
  ).toBeVisible();
  expect(within(dialog).queryByText("Wiki")).not.toBeInTheDocument();
});

test("skips the integrations that are off in this chat", () => {
  render(
    <IntegrationConnectPrompt
      agentId={8}
      toolConfiguration={{
        ready: true,
        isIntegrationEnabled: (id) => id !== reports.id,
      }}
    />
  );
  expect(
    screen.getByRole("button", { name: "1 integration not connected" })
  ).toBeVisible();
});

test("keeps a Required integration that a stale switch turned off", () => {
  mockIntegrations = [
    {
      ...reports,
      access: { ...reports.access, required: true },
    },
  ];
  render(
    <IntegrationConnectPrompt
      agentId={8}
      toolConfiguration={{ ready: true, isIntegrationEnabled: () => false }}
    />
  );
  expect(
    screen.getByRole("button", { name: "1 integration not connected" })
  ).toBeVisible();
});

test("shows nothing when every integration is connected", () => {
  mockIntegrations = [
    makeMemberIntegration({
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "connected", reason: null }),
    }),
  ];
  render(
    <IntegrationConnectPrompt
      agentId={8}
      toolConfiguration={{ ready: true, isIntegrationEnabled: () => true }}
    />
  );
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("reads the statuses again when the user opens it, not on each render", async () => {
  const { rerender } = render(
    <IntegrationConnectPrompt
      agentId={8}
      toolConfiguration={{ ready: true, isIntegrationEnabled: () => true }}
    />
  );
  rerender(
    <IntegrationConnectPrompt
      agentId={8}
      toolConfiguration={{ ready: true, isIntegrationEnabled: () => true }}
    />
  );
  expect(mockRefresh).not.toHaveBeenCalled();
  await user().click(
    screen.getByRole("button", { name: "2 integrations not connected" })
  );
  expect(mockRefresh).toHaveBeenCalledTimes(1);
});

test("a row that only an admin can fix says why once", () => {
  render(
    <IntegrationConnectModal
      integrations={[shared]}
      returnPath="/app"
      onClose={() => {}}
    />
  );
  expect(screen.getAllByText("Ask your admin to set this up.")).toHaveLength(1);
});

test("a row that only a new Onyx sign-in fixes says to sign in with SSO, as an error", () => {
  const reason = "Sign in to Onyx with single sign-on to use this integration.";
  const sso =
    "This integration uses your single sign-on. Sign out of Onyx and sign in again with SSO to use it.";
  render(
    <IntegrationConnectModal
      integrations={[
        makeMemberIntegration({
          name: "Wiki",
          auth_method: "onyx_login",
          status: {
            state: "needs_reconnect",
            reason,
            uses_organization_connection: false,
          },
          access: makeAccess({
            reason: "onyx_login_unavailable",
            message: reason,
          }),
        }),
      ]}
      returnPath="/app"
      onClose={() => {}}
    />
  );
  expect(screen.getByText(sso)).toHaveClass("text-status-error-05");
  expect(screen.queryByText(reason)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Connect Wiki" })
  ).not.toBeInTheDocument();
});
