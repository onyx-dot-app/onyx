import { useState, type ReactElement } from "react";
import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import { makeMemberIntegration } from "@tests/setup/memberIntegrationTestUtils";
import TaskActionPolicies from "@/sections/scheduledTasks/TaskActionPolicies";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  TaskIntegrationLink,
  TaskIntegrationView,
} from "@/lib/scheduledTasks/taskTypes";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: jest.fn() }),
  usePathname: () => "/app/scheduled-tasks",
}));
// Connecting marks the integration connected on the server, then reports
// it, as a finished sign-in does.
jest.mock("@/sections/plugins/IntegrationConnectButton", () => ({
  __esModule: true,
  default: function MockConnectButton({
    integration,
    onConnected,
    onRedirect,
  }: {
    integration: { id: number; name: string };
    onConnected?: () => void;
    onRedirect?: () => void;
  }) {
    return (
      <>
        <button
          onClick={() => {
            mockData = mockData.map((item) =>
              item.id === integration.id
                ? { ...item, status: { state: "connected", reason: null } }
                : item
            );
            onConnected?.();
          }}
        >
          Connect {integration.name}
        </button>
        <button onClick={() => onRedirect?.()}>
          Redirect {integration.name}
        </button>
      </>
    );
  },
}));

const LINEAR_MCP: TaskIntegrationView = {
  id: 7,
  name: "Linear",
  kind: "mcp",
  app_type: null,
  status: { state: "connected", reason: null },
  actions: [
    {
      key: "search",
      display_name: "Search issues",
      description: "Find issues",
      integration_policy: "allow",
      locked: false,
    },
    {
      key: "create",
      display_name: "Create issue",
      description: null,
      integration_policy: "ask",
      locked: false,
    },
  ],
  enabled: true,
  action_settings: { default: "inherit", actions: {} },
  runnable: true,
};

function integrationView(
  overrides: Partial<TaskIntegrationView> = {}
): TaskIntegrationView {
  return { ...LINEAR_MCP, ...overrides };
}

let mockData: TaskIntegrationView[] = [integrationView()];
const mockSave = jest.fn();
let fetchSpy: jest.SpyInstance;

const mockRedirect = jest.fn();

function Form({
  taskId = null,
  restored = null,
}: {
  taskId?: string | null;
  restored?: {
    links: TaskIntegrationLink[];
    connectingId: number | null;
  } | null;
}) {
  const [value, setValue] = useState<TaskIntegrationLink[] | null>(null);
  return (
    <>
      <TaskActionPolicies
        taskId={taskId}
        value={value}
        onChange={setValue}
        restored={restored}
        onRedirect={mockRedirect}
        url={
          taskId
            ? SWR_KEYS.chatScheduledTaskActionPolicies(taskId)
            : SWR_KEYS.chatScheduledTaskCatalog
        }
      />
      <button disabled={value === null} onClick={() => mockSave(value)}>
        Save task
      </button>
    </>
  );
}

async function renderLoaded(ui: ReactElement) {
  render(ui);
  await screen.findByRole("switch", { name: "Enable Linear for this task" });
}

beforeEach(() => {
  mockData = [integrationView()];
  mockSave.mockClear();
  mockRedirect.mockClear();
  fetchSpy = jest.spyOn(global, "fetch").mockImplementation(async (input) =>
    String(input).startsWith(SWR_KEYS.integrations)
      ? new Response(
          JSON.stringify(
            mockData.map((item) =>
              makeMemberIntegration({
                id: item.id,
                name: item.name,
                status: item.status,
              })
            )
          )
        )
      : new Response(JSON.stringify(mockData))
  );
});

afterEach(() => {
  jest.restoreAllMocks();
});

it("starts a new task with each connected integration on and turns one off", async () => {
  const user = setupUser();
  await renderLoaded(<Form />);
  expect(screen.getByText("1 allow · 1 ask · 0 blocked")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Save task" }));
  expect(mockSave).toHaveBeenLastCalledWith([
    {
      integration_id: 7,
      action_settings: { default: "inherit", actions: {} },
    },
  ]);

  await user.click(
    screen.getByRole("switch", { name: "Enable Linear for this task" })
  );
  expect(screen.getByText("Disabled for this task")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Save task" }));
  expect(mockSave).toHaveBeenLastCalledWith([]);
});

it("keeps the stored settings of an existing task", async () => {
  const user = setupUser();
  mockData = [
    integrationView({
      enabled: true,
      action_settings: { default: "ask", actions: { search: "allow" } },
    }),
  ];
  await renderLoaded(<Form taskId="task-1" />);
  expect(fetchSpy).toHaveBeenCalledWith(
    "/api/scheduled-tasks/task-1/action-policies"
  );
  expect(screen.getByText("1 allow · 1 ask · 0 blocked")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Save task" }));
  expect(mockSave).toHaveBeenLastCalledWith([
    {
      integration_id: 7,
      action_settings: { default: "ask", actions: { search: "allow" } },
    },
  ]);
});

it("turning an integration off and on again keeps its action settings", async () => {
  const user = setupUser();
  mockData = [
    integrationView({
      enabled: true,
      action_settings: { default: "ask", actions: { search: "allow" } },
    }),
  ];
  await renderLoaded(<Form taskId="task-1" />);
  const toggle = screen.getByRole("switch", {
    name: "Enable Linear for this task",
  });
  await user.click(toggle);
  await user.click(toggle);
  await user.click(screen.getByRole("button", { name: "Save task" }));
  expect(mockSave).toHaveBeenLastCalledWith([
    {
      integration_id: 7,
      action_settings: { default: "ask", actions: { search: "allow" } },
    },
  ]);
});

it("editing an integration that was turned off keeps its other settings", async () => {
  const user = setupUser();
  mockData = [
    integrationView({
      enabled: true,
      action_settings: { default: "ask", actions: { search: "blocked" } },
    }),
  ];
  await renderLoaded(<Form taskId="task-1" />);
  await user.click(
    screen.getByRole("switch", { name: "Enable Linear for this task" })
  );
  await user.click(screen.getByRole("button", { name: "Manage actions" }));
  await user.click(
    screen.getByRole("combobox", { name: "Setting for Create issue" })
  );
  await user.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}{ArrowDown}{Enter}");
  await user.click(screen.getByRole("button", { name: "Save changes" }));
  await user.click(screen.getByRole("button", { name: "Save task" }));
  expect(mockSave).toHaveBeenLastCalledWith([
    {
      integration_id: 7,
      action_settings: {
        default: "ask",
        actions: { search: "blocked", create: "blocked" },
      },
    },
  ]);
});

it("does not offer Allow for a locked action", async () => {
  const user = setupUser();
  mockData = [
    integrationView({
      actions: LINEAR_MCP.actions.map((action) => ({
        ...action,
        locked: action.key === "create",
      })),
    }),
  ];
  await renderLoaded(<Form />);
  await user.click(screen.getByRole("button", { name: "Manage actions" }));
  await user.click(
    screen.getByRole("combobox", { name: "Setting for Create issue" })
  );
  expect(screen.getByRole("option", { name: "Allow" })).toHaveAttribute(
    "aria-disabled",
    "true"
  );
});

it("counts a locked task Allow with the integration policy", async () => {
  mockData = [
    integrationView({
      enabled: true,
      action_settings: { default: "allow", actions: {} },
      actions: LINEAR_MCP.actions.map((action) => ({
        ...action,
        locked: action.key === "create",
      })),
    }),
  ];
  await renderLoaded(<Form taskId="task-1" />);
  expect(screen.getByText("1 allow · 1 ask · 0 blocked")).toBeInTheDocument();
});

it("sets an action to Allow, Ask, Blocked or the integration setting", async () => {
  const user = setupUser();
  await renderLoaded(<Form />);
  await user.click(screen.getByRole("button", { name: "Manage actions" }));
  await user.click(
    screen.getByRole("combobox", { name: "Setting for Create issue" })
  );
  for (const label of [
    "Use integration setting (Ask)",
    "Allow",
    "Ask",
    "Blocked",
  ])
    expect(screen.getByRole("option", { name: label })).toBeInTheDocument();
  await user.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}{ArrowDown}{Enter}");
  await user.click(screen.getByRole("button", { name: "Save changes" }));

  expect(screen.getByText("1 allow · 0 ask · 1 blocked")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Save task" }));
  expect(mockSave).toHaveBeenLastCalledWith([
    {
      integration_id: 7,
      action_settings: { default: "inherit", actions: { create: "blocked" } },
    },
  ]);
});

const NOT_CONNECTED = {
  state: "not_connected",
  reason: "Connect your Linear account to use it.",
} as const;

it("a saved task shows a linked integration that is not connected and keeps it", async () => {
  const user = setupUser();
  mockData = [
    integrationView({ status: NOT_CONNECTED }),
    integrationView({
      id: 8,
      name: "Notion",
      status: { state: "not_connected", reason: null },
      enabled: false,
      action_settings: null,
    }),
  ];
  await renderLoaded(<Form taskId="task-1" />);

  const linear = screen.getByRole("group", { name: "Linear" });
  expect(
    within(linear).getByText("Connect your Linear account to use it.")
  ).toBeVisible();
  expect(
    within(linear).getByRole("button", { name: "Connect Linear" })
  ).toBeVisible();
  // An integration the task does not link and the user has not connected
  // waits behind Connect an integration.
  expect(screen.queryByRole("group", { name: "Notion" })).toBeNull();

  await user.click(screen.getByRole("button", { name: "Save task" }));
  expect(mockSave).toHaveBeenLastCalledWith([
    { integration_id: 7, action_settings: { default: "inherit", actions: {} } },
  ]);
});

it("a new task hides integrations that are not connected and connects one in place", async () => {
  const user = setupUser();
  mockData = [
    integrationView(),
    integrationView({ id: 8, name: "Notion", status: NOT_CONNECTED }),
  ];
  await renderLoaded(<Form />);
  expect(screen.queryByRole("group", { name: "Notion" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Save task" }));
  expect(mockSave).toHaveBeenLastCalledWith([
    { integration_id: 7, action_settings: { default: "inherit", actions: {} } },
  ]);

  await user.click(
    screen.getByRole("button", { name: "Connect an integration" })
  );
  const dialog = await screen.findByRole("dialog");
  await user.click(
    within(dialog).getByRole("button", { name: "Connect Notion" })
  );

  await user.click(within(dialog).getByRole("button", { name: "Done" }));
  expect(
    await screen.findByRole("switch", { name: "Enable Notion for this task" })
  ).toBeChecked();
  expect(
    screen.queryByRole("button", { name: "Connect an integration" })
  ).toBeNull();
  await user.click(screen.getByRole("button", { name: "Save task" }));
  expect(mockSave).toHaveBeenLastCalledWith([
    { integration_id: 7, action_settings: { default: "inherit", actions: {} } },
    { integration_id: 8, action_settings: { default: "inherit", actions: {} } },
  ]);
});

it("reports a sign-in that leaves the page, and restores the form after it", async () => {
  const user = setupUser();
  mockData = [
    integrationView(),
    integrationView({ id: 8, name: "Notion", status: NOT_CONNECTED }),
  ];
  const { unmount } = render(<Form />);
  await user.click(
    await screen.findByRole("button", { name: "Connect an integration" })
  );
  await user.click(
    within(await screen.findByRole("dialog")).getByRole("button", {
      name: "Redirect Notion",
    })
  );
  expect(mockRedirect).toHaveBeenCalledWith(8);
  unmount();

  // The user had turned Linear off; the callback connected Notion.
  mockData = [integrationView(), integrationView({ id: 8, name: "Notion" })];
  await renderLoaded(<Form restored={{ links: [], connectingId: 8 }} />);
  expect(
    screen.getByRole("switch", { name: "Enable Linear for this task" })
  ).not.toBeChecked();
  expect(
    screen.getByRole("switch", { name: "Enable Notion for this task" })
  ).toBeChecked();
});

it("reports a load failure without enabling the parent save", async () => {
  fetchSpy.mockImplementation(
    async () =>
      new Response(JSON.stringify({ detail: "offline" }), { status: 500 })
  );
  render(<Form />);
  expect(
    await screen.findByText("Could not load approval settings.")
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save task" })).toBeDisabled();
});

it("warns when a linked integration cannot run", async () => {
  mockData = [integrationView({ enabled: true, runnable: false })];
  await renderLoaded(<Form taskId="task-1" />);
  expect(
    screen.getByText("The task skips Linear because it cannot run now.")
  ).toBeVisible();
});
