import { useState } from "react";
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import TaskActionPolicies, {
  type RestoredIntegrations,
} from "@/sections/scheduledTasks/TaskActionPolicies";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  TaskActionSettings,
  TaskIntegrationLink,
  TaskIntegrationProblem,
  TaskIntegrationView,
} from "@/lib/scheduledTasks/taskTypes";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { TemplateIntegration } from "@/lib/scheduledTasks/templates";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: jest.fn() }),
  usePathname: () => "/app/automations",
}));

const INHERIT: TaskActionSettings = { default: "inherit", actions: {} };

const LINEAR_MCP: TaskIntegrationView = {
  id: 7,
  name: "Linear",
  kind: "mcp",
  status: { state: "connected", reason: null },
  actions: [
    {
      id: 1,
      key: "search",
      available: true,
      display_name: "Search issues",
      description: "Find issues",
      read_only: true,
      integration_policy: "allow",
      locked: false,
    },
    {
      id: 2,
      key: "create",
      available: true,
      display_name: "Create issue",
      description: null,
      read_only: false,
      integration_policy: "ask",
      locked: false,
    },
  ],
  enabled: true,
  action_settings: INHERIT,
  runnable: true,
};

function integrationView(
  overrides: Partial<TaskIntegrationView> = {}
): TaskIntegrationView {
  return { ...LINEAR_MCP, ...overrides };
}

function lockedActions(keys: string[]) {
  return LINEAR_MCP.actions.map((action) => ({
    ...action,
    locked: keys.includes(action.key),
  }));
}

function link(
  integration_id: number,
  action_settings: TaskActionSettings = INHERIT
): TaskIntegrationLink {
  return { integration_id, action_settings };
}

let mockData: TaskIntegrationView[] = [integrationView()];
let mockMembers: MemberIntegration[] = [];
const mockSave = jest.fn();
let fetchSpy: jest.SpyInstance;

const mockEdit = jest.fn();

function Form({
  taskId = null,
  problems,
  restored,
  suggested,
}: {
  taskId?: string | null;
  problems?: TaskIntegrationProblem[];
  restored?: RestoredIntegrations;
  suggested?: TemplateIntegration;
}) {
  const [value, setValue] = useState<TaskIntegrationLink[] | null>(null);
  return (
    <>
      <TaskActionPolicies
        taskId={taskId}
        value={value}
        onChange={setValue}
        onEdit={mockEdit}
        url={
          taskId
            ? SWR_KEYS.chatScheduledTaskActionPolicies(taskId)
            : SWR_KEYS.chatScheduledTaskCatalog
        }
        problems={problems}
        restored={restored}
        suggested={suggested}
      />
      <button disabled={value === null} onClick={() => mockSave(value)}>
        Save task
      </button>
    </>
  );
}

type User = ReturnType<typeof setupUser>;

const enableSwitch = (name: string) =>
  screen.getByRole("switch", { name: `Enable ${name} for this automation` });
const setting = (action: string) =>
  within(screen.getByRole("group", { name: `Setting for ${action}` }));
const openSettings = (user: User) =>
  user.click(screen.getByRole("button", { name: "Linear Approval settings" }));
const saveChanges = (user: User) =>
  user.click(screen.getByRole("button", { name: "Save changes" }));

async function expectSaved(user: User, ...links: TaskIntegrationLink[]) {
  await user.click(screen.getByRole("button", { name: "Save task" }));
  expect(mockSave).toHaveBeenLastCalledWith(links);
}

async function renderLoaded(props: Parameters<typeof Form>[0] = {}) {
  render(<Form {...props} />, { swrConfig: { focusThrottleInterval: 0 } });
  await screen.findByRole("switch", {
    name: "Enable Linear for this automation",
  });
}

function refetch(data: TaskIntegrationView[]) {
  mockData = data;
  act(() => {
    window.dispatchEvent(new Event("focus"));
  });
}

beforeEach(() => {
  mockData = [integrationView()];
  mockMembers = [];
  mockSave.mockClear();
  mockEdit.mockClear();
  fetchSpy = jest.spyOn(global, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url === "/api/integrations")
      return new Response(JSON.stringify(mockMembers));
    if (url.startsWith("/api/integrations/")) {
      mockMembers = mockMembers.map((member) => ({
        ...member,
        access: { ...member.access, state: "connected" as const, reason: null },
      }));
      return new Response(JSON.stringify(mockMembers[0]));
    }
    return new Response(JSON.stringify(mockData));
  });
});

afterEach(() => {
  jest.restoreAllMocks();
});

it("starts a new task with each integration on and turns one off", async () => {
  const user = setupUser();
  await renderLoaded();
  expect(screen.getByText("1 allow · 1 ask · 0 blocked")).toBeInTheDocument();
  await expectSaved(user, link(7));

  await user.click(enableSwitch("Linear"));
  expect(screen.getByText("Disabled for this automation")).toBeInTheDocument();
  await expectSaved(user);
});

it("keeps the stored settings of an existing task across turning it off and on", async () => {
  const user = setupUser();
  const stored: TaskActionSettings = {
    default: "ask",
    actions: { 1: "allow" },
  };
  mockData = [integrationView({ action_settings: stored })];
  await renderLoaded({ taskId: "task-1" });
  expect(fetchSpy).toHaveBeenCalledWith(
    "/api/scheduled-tasks/task-1/action-policies"
  );
  expect(screen.getByText("1 allow · 1 ask · 0 blocked")).toBeInTheDocument();
  await expectSaved(user, link(7, stored));

  await user.click(enableSwitch("Linear"));
  await user.click(enableSwitch("Linear"));
  await expectSaved(user, link(7, stored));
});

it("editing an integration that was turned off keeps its other settings", async () => {
  const user = setupUser();
  mockData = [
    integrationView({
      action_settings: { default: "ask", actions: { 1: "blocked" } },
    }),
  ];
  await renderLoaded({ taskId: "task-1" });
  await user.click(enableSwitch("Linear"));
  await openSettings(user);
  await user.click(
    setting("Create issue").getByRole("button", { name: "Blocked" })
  );
  await saveChanges(user);
  await expectSaved(
    user,
    link(7, {
      default: "ask",
      actions: { 1: "blocked", 2: "blocked" },
    })
  );
});

it("disables Allow for a locked action but lets it go back to an inherited Allow", async () => {
  const user = setupUser();
  mockData = [
    integrationView({ actions: lockedActions(["search", "create"]) }),
  ];
  await renderLoaded();
  await openSettings(user);
  expect(
    setting("Create issue").getByRole("button", { name: "Allow" })
  ).toBeDisabled();

  const search = setting("Search issues");
  await user.click(search.getByRole("button", { name: "Ask" }));
  await user.click(search.getByRole("button", { name: "Allow" }));
  expect(search.getByRole("button", { name: "Allow" })).toHaveAttribute(
    "aria-pressed",
    "true"
  );
  await saveChanges(user);
  await expectSaved(
    user,
    link(7, { default: "inherit", actions: { 1: "inherit" } })
  );
});

it("counts a locked task Allow with the integration policy", async () => {
  mockData = [
    integrationView({
      action_settings: { default: "allow", actions: {} },
      actions: lockedActions(["create"]),
    }),
  ];
  await renderLoaded({ taskId: "task-1" });
  expect(screen.getByText("1 allow · 1 ask · 0 blocked")).toBeInTheDocument();
});

it("sets an action, sets all actions and resets to the integration settings", async () => {
  const user = setupUser();
  await renderLoaded();
  await openSettings(user);
  expect(
    setting("Search issues").getByRole("button", { name: "Allow" })
  ).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("Read")).toBeInTheDocument();
  expect(screen.getByText("Write")).toBeInTheDocument();
  await user.click(
    setting("Create issue").getByRole("button", { name: "Blocked" })
  );
  await saveChanges(user);
  expect(screen.getByText("1 allow · 0 ask · 1 blocked")).toBeInTheDocument();
  await expectSaved(
    user,
    link(7, { default: "inherit", actions: { 2: "blocked" } })
  );

  await openSettings(user);
  await user.click(
    within(screen.getByRole("group", { name: "Set all" })).getByRole("button", {
      name: "Ask",
    })
  );
  await saveChanges(user);
  expect(screen.getByText("0 allow · 2 ask · 0 blocked")).toBeInTheDocument();

  await openSettings(user);
  await user.click(
    screen.getByRole("button", { name: "Reset to integration settings" })
  );
  await saveChanges(user);
  await expectSaved(user, link(7));
});

it("connects an integration from the connect modal and adds it to the task", async () => {
  const user = setupUser();
  mockMembers = [
    makeMemberIntegration({
      id: 9,
      name: "Jira",
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "not_connected", reason: "turned_off" }),
    }),
  ];
  await renderLoaded();
  refetch(mockData);
  expect(mockEdit).not.toHaveBeenCalled();

  await user.click(screen.getByRole("button", { name: "Connect one" }));
  expect(
    screen.getByRole("link", { name: "Browse all in Customize" })
  ).toHaveAttribute("href", "/app/customize/integrations");
  mockData = [integrationView(), integrationView({ id: 9, name: "Jira" })];
  await user.click(screen.getByRole("button", { name: "Connect Jira" }));
  await waitFor(() =>
    expect(
      screen.queryByRole("button", { name: "Connect Jira" })
    ).not.toBeInTheDocument()
  );
  await user.click(screen.getByRole("button", { name: "Done" }));
  await screen.findByRole("switch", {
    name: "Enable Jira for this automation",
  });
  // The user asked for Jira, so its arrival counts as an edit.
  expect(mockEdit).toHaveBeenCalled();
  await expectSaved(user, link(7), link(9));
});

it("counts a reconnect of an integration that left the list as an edit", async () => {
  const user = setupUser();
  const jira = integrationView({ id: 9, name: "Jira" });
  mockData = [integrationView(), jira];
  mockMembers = [
    makeMemberIntegration({
      id: 9,
      name: "Jira",
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "not_connected", reason: "turned_off" }),
    }),
  ];
  await renderLoaded();
  refetch([integrationView()]);
  await waitFor(() =>
    expect(
      screen.queryByRole("switch", { name: "Enable Jira for this automation" })
    ).not.toBeInTheDocument()
  );
  expect(mockEdit).not.toHaveBeenCalled();

  await user.click(screen.getByRole("button", { name: "Connect one" }));
  mockData = [integrationView(), jira];
  await user.click(screen.getByRole("button", { name: "Connect Jira" }));
  await user.click(screen.getByRole("button", { name: "Done" }));
  await screen.findByRole("switch", {
    name: "Enable Jira for this automation",
  });
  expect(mockEdit).toHaveBeenCalled();
  await expectSaved(user, link(7), link(9));
});

it("does not add an integration whose connect ends after the user turned it off", async () => {
  const user = setupUser();
  mockMembers = [
    makeMemberIntegration({
      id: 9,
      name: "Jira",
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "not_connected", reason: "turned_off" }),
    }),
  ];
  await renderLoaded();
  let finishTurnOn: () => void = () => {};
  const serve = fetchSpy.getMockImplementation()!;
  fetchSpy.mockImplementation((input, init) =>
    String(input).endsWith("/enabled")
      ? new Promise<Response>((resolve) => {
          finishTurnOn = () => resolve(serve(input, init));
        })
      : serve(input, init)
  );

  await user.click(screen.getByRole("button", { name: "Connect one" }));
  await user.click(screen.getByRole("button", { name: "Connect Jira" }));
  await user.click(screen.getByRole("button", { name: "Done" }));
  refetch([integrationView(), integrationView({ id: 9, name: "Jira" })]);
  await user.click(
    await screen.findByRole("switch", {
      name: "Enable Jira for this automation",
    })
  );
  await user.click(enableSwitch("Jira"));
  const catalogFetches = () =>
    fetchSpy.mock.calls.filter(
      ([input]) => String(input) === SWR_KEYS.chatScheduledTaskCatalog
    ).length;
  const before = catalogFetches();
  await act(async () => finishTurnOn());
  await waitFor(() => expect(catalogFetches()).toBeGreaterThan(before));

  expect(enableSwitch("Jira")).not.toBeChecked();
  await expectSaved(user, link(7));
});

it("drops a stored action that a refetch no longer lists", async () => {
  const user = setupUser();
  const stored: TaskActionSettings = {
    default: "inherit",
    actions: { 1: "allow", 2: "blocked" },
  };
  mockData = [integrationView({ action_settings: stored })];
  await renderLoaded({ taskId: "task-1" });
  await expectSaved(user, link(7, stored));

  refetch([
    integrationView({
      action_settings: stored,
      actions: LINEAR_MCP.actions.filter((action) => action.key !== "create"),
    }),
  ]);
  const trimmed = { default: "inherit", actions: { 1: "allow" } } as const;
  await waitFor(() =>
    expect(screen.getByText("1 allow · 0 ask · 0 blocked")).toBeInTheDocument()
  );
  await expectSaved(user, link(7, trimmed));

  await user.click(enableSwitch("Linear"));
  await user.click(enableSwitch("Linear"));
  await expectSaved(user, link(7, trimmed));
});

it("hides an unavailable action and keeps its stored setting", async () => {
  const user = setupUser();
  const stored: TaskActionSettings = {
    default: "inherit",
    actions: { 1: "allow", 2: "blocked" },
  };
  mockData = [
    integrationView({
      action_settings: stored,
      actions: LINEAR_MCP.actions.map((action) =>
        action.id === 2 ? { ...action, available: false } : action
      ),
    }),
  ];
  await renderLoaded({ taskId: "task-1" });
  expect(screen.getByText("1 allow · 0 ask · 0 blocked")).toBeInTheDocument();
  await openSettings(user);
  expect(screen.queryByText("Create issue")).not.toBeInTheDocument();
  await user.click(
    setting("Search issues").getByRole("button", { name: "Ask" })
  );
  await saveChanges(user);
  await expectSaved(
    user,
    link(7, { default: "inherit", actions: { 1: "ask", 2: "blocked" } })
  );
});

it("does not add a readied integration that the user turns off before the list returns", async () => {
  const user = setupUser();
  mockMembers = [
    makeMemberIntegration({
      id: 9,
      name: "Jira",
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "not_connected", reason: "turned_off" }),
    }),
  ];
  const held: Array<() => void> = [];
  const hold = (input: RequestInfo | URL) =>
    String(input) === SWR_KEYS.chatScheduledTaskCatalog ||
    String(input).endsWith("/enabled");
  const serve = fetchSpy.getMockImplementation()!;
  fetchSpy.mockImplementation((input, init) =>
    hold(input)
      ? new Promise<Response>((resolve) => {
          held.push(() => resolve(serve(input, init)));
        })
      : serve(input, init)
  );
  const release = async (count: number) => {
    await waitFor(() => expect(held.length).toBeGreaterThanOrEqual(count));
    await act(async () => held.splice(0, count).forEach((go) => go()));
  };
  render(<Form />);
  // The first list is still loading when the turn-on starts.
  await user.click(screen.getByRole("button", { name: "Connect one" }));
  await user.click(await screen.findByRole("button", { name: "Connect Jira" }));
  mockData = [integrationView(), integrationView({ id: 9, name: "Jira" })];
  await release(2);
  // The modal hides the list from the accessibility tree.
  await screen.findByRole("switch", {
    name: "Enable Jira for this automation",
    hidden: true,
  });
  // The turn-on ends and waits for the next list, which the user beats.
  await waitFor(() => expect(held.length).toBe(1));
  await user.click(screen.getByRole("button", { name: "Done" }));
  await user.click(enableSwitch("Jira"));
  await release(1);

  expect(enableSwitch("Jira")).not.toBeChecked();
  await expectSaved(user, link(7));
});

it("drops an action that leaves the integration while its approval settings are open", async () => {
  const user = setupUser();
  const stored: TaskActionSettings = {
    default: "inherit",
    actions: { 1: "allow", 2: "blocked" },
  };
  mockData = [integrationView({ action_settings: stored })];
  await renderLoaded({ taskId: "task-1" });

  await openSettings(user);
  refetch([
    integrationView({
      action_settings: stored,
      actions: LINEAR_MCP.actions.filter((action) => action.key !== "create"),
    }),
  ]);
  await user.click(
    setting("Search issues").getByRole("button", { name: "Ask" })
  );
  await saveChanges(user);
  await expectSaved(
    user,
    link(7, { default: "inherit", actions: { 1: "ask" } })
  );
});

it("offers to connect one when no integration is connected", async () => {
  mockData = [];
  render(<Form />);
  expect(
    await screen.findByText("You have no connected integrations.")
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Connect one" })).toBeVisible();
});

it("shows lost and removed integrations as rows and removes a deleted one", async () => {
  const user = setupUser();
  render(
    <Form
      taskId="task-1"
      problems={[
        { integration_id: 3, name: "Linear", kind: "no_access" },
        {
          integration_id: null,
          name: "Notion",
          kind: "removed",
          removed_id: 5,
        },
      ]}
    />
  );
  expect(
    await screen.findByText("Linear is no longer available to you.")
  ).toBeVisible();
  expect(screen.getByText("Notion was deleted.")).toBeVisible();
  await user.click(
    screen.getByRole("button", { name: "Remove Notion from this automation" })
  );
  expect(fetchSpy).toHaveBeenCalledWith(
    "/api/scheduled-tasks/task-1/removed-integrations/5",
    expect.objectContaining({ method: "DELETE" })
  );
});

it.each([
  [
    "shows the sign-in reason of an integration that is not connected",
    {
      status: {
        state: "not_connected",
        reason: "Connect your Linear account to use it.",
      },
    },
    "Connect your Linear account to use it.",
  ],
  [
    "warns when a linked integration cannot run",
    { runnable: false },
    "Linear cannot run now. A run that uses it waits until it works.",
  ],
] as const)("%s", async (_, overrides, text) => {
  mockData = [integrationView(overrides as Partial<TaskIntegrationView>)];
  render(<Form taskId="task-1" />);
  expect(await screen.findByText(text)).toBeVisible();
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

it("drops a link that leaves the list and brings it back without lost actions", async () => {
  const user = setupUser();
  const github = integrationView({
    id: 8,
    name: "GitHub",
    action_settings: {
      default: "ask",
      actions: { 1: "allow", 2: "blocked" },
    },
  });
  mockData = [integrationView(), github];
  await renderLoaded({ taskId: "task-1" });
  await screen.findByRole("switch", {
    name: "Enable GitHub for this automation",
  });

  refetch([integrationView()]);
  await waitFor(() =>
    expect(
      screen.queryByRole("switch", {
        name: "Enable GitHub for this automation",
      })
    ).not.toBeInTheDocument()
  );
  await expectSaved(user, link(7));

  refetch([
    integrationView(),
    {
      ...github,
      action_settings: null,
      actions: LINEAR_MCP.actions.slice(0, 1),
    },
  ]);
  await screen.findByRole("switch", {
    name: "Enable GitHub for this automation",
  });
  await expectSaved(
    user,
    link(7),
    link(8, { default: "ask", actions: { 1: "allow" } })
  );
});

it.each<[string, RestoredIntegrations, TaskIntegrationLink[]]>([
  [
    "restores only links the list still has, without actions it lost, and turns on the one that connected",
    {
      links: [
        link(7, {
          default: "ask",
          actions: { 1: "allow", 99: "blocked" },
        }),
        link(99),
      ],
      connectingId: 9,
    },
    [link(7, { default: "ask", actions: { 1: "allow" } }), link(9)],
  ],
  [
    "starts from the list after a redirect that left before it loaded",
    { links: null, connectingId: 9 },
    [link(7), link(9)],
  ],
  [
    "does not add the integration of a sign-in that failed",
    { links: [], connectingId: 10 },
    [],
  ],
])("%s", async (_, restored, expected) => {
  const user = setupUser();
  mockData = [
    integrationView(),
    integrationView({ id: 9, name: "Jira", enabled: false }),
    integrationView({
      id: 10,
      name: "Notion",
      enabled: false,
      status: { state: "needs_reconnect", reason: "Expired" },
    }),
  ];
  await renderLoaded({ restored });
  await expectSaved(user, ...expected);
});

it("keeps the copied settings of an integration that joins the list later", async () => {
  const user = setupUser();
  const copied = link(8, { default: "ask", actions: { 2: "blocked" } });
  await renderLoaded({ restored: { links: [copied], connectingId: null } });
  await expectSaved(user);

  refetch([integrationView(), integrationView({ id: 8, name: "GitHub" })]);
  await screen.findByRole("switch", {
    name: "Enable GitHub for this automation",
  });
  await expectSaved(user, copied);
});

it("keeps the copied settings of the integration that a sign-in redirect connected", async () => {
  const user = setupUser();
  const copied = link(9, { default: "ask", actions: { 2: "blocked" } });
  mockData = [integrationView({ id: 9, name: "Jira" })];
  render(<Form restored={{ links: [], connectingId: 9, copied: [copied] }} />);
  await screen.findByRole("switch", {
    name: "Enable Jira for this automation",
  });
  await expectSaved(user, copied);
});

it("offers Connect and the task switch on a row whose integration needs sign-in", async () => {
  const user = setupUser();
  const signedOut = {
    state: "not_connected",
    reason: null,
    uses_organization_connection: false,
  } as const;
  mockMembers = [
    makeMemberIntegration({
      id: 7,
      status: signedOut,
      access: makeAccess({ state: "not_connected", reason: "never_connected" }),
    }),
  ];
  mockData = [integrationView({ status: signedOut })];
  render(<Form taskId="task-1" />);

  expect(
    await screen.findByRole("button", { name: "Connect Linear" })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Linear Approval settings" })
  ).not.toBeInTheDocument();
  // The owner can take an integration that cannot run off the task.
  await user.click(enableSwitch("Linear"));
  await expectSaved(user);
});

it("counts a connect from a row whose integration needs sign-in as an edit", async () => {
  const user = setupUser();
  // The member can connect without a sign-in page, so the connect ends here.
  mockMembers = [
    makeMemberIntegration({
      id: 7,
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "not_connected", reason: "turned_off" }),
    }),
  ];
  mockData = [
    integrationView({ status: { state: "not_connected", reason: null } }),
  ];
  render(<Form taskId="task-1" />);

  const connect = await screen.findByRole("button", { name: "Connect Linear" });
  expect(mockEdit).not.toHaveBeenCalled();
  mockData = [integrationView()];
  await user.click(connect);
  await waitFor(() => expect(mockEdit).toHaveBeenCalled());
});

it("offers a retry on a signed-out row when the member data fails to load", async () => {
  const user = setupUser();
  const serve = fetchSpy.getMockImplementation()!;
  let membersFail = true;
  fetchSpy.mockImplementation((input, init) =>
    membersFail && String(input) === "/api/integrations"
      ? Promise.resolve(new Response("{}", { status: 500 }))
      : serve(input, init)
  );
  const signedOut = {
    state: "not_connected",
    reason: null,
    uses_organization_connection: false,
  } as const;
  mockData = [integrationView({ status: signedOut })];
  render(<Form taskId="task-1" />);

  const retry = await screen.findByRole("button", { name: "Try again" });
  expect(
    screen.queryByRole("button", { name: "Linear Approval settings" })
  ).not.toBeInTheDocument();
  expect(enableSwitch("Linear")).toBeChecked();

  membersFail = false;
  mockMembers = [
    makeMemberIntegration({
      id: 7,
      status: signedOut,
      access: makeAccess({ state: "not_connected", reason: "never_connected" }),
    }),
  ];
  await user.click(retry);
  expect(
    await screen.findByRole("button", { name: "Connect Linear" })
  ).toBeVisible();
});

const SLACK: TemplateIntegration = { catalogKey: "slack", name: "Slack" };

function slackMember(fields: Partial<MemberIntegration> = {}) {
  return makeMemberIntegration({
    id: 9,
    name: "Slack",
    catalog_key: "slack",
    status: {
      state: "connected",
      reason: null,
      uses_organization_connection: false,
    },
    access: makeAccess({ state: "not_connected", reason: "turned_off" }),
    ...fields,
  });
}

it("offers to connect the template's integration and adds it to the task", async () => {
  const user = setupUser();
  mockMembers = [slackMember()];
  await renderLoaded({ suggested: SLACK });

  expect(
    await screen.findByText(
      "This automation uses Slack. Connect it so that runs can read from it."
    )
  ).toBeVisible();
  mockData = [integrationView(), integrationView({ id: 9, name: "Slack" })];
  await user.click(screen.getByRole("button", { name: "Connect Slack" }));
  await screen.findByRole("switch", {
    name: "Enable Slack for this automation",
  });
  expect(
    screen.queryByText(
      "This automation uses Slack. Connect it so that runs can read from it."
    )
  ).not.toBeInTheDocument();
  await expectSaved(user, link(7), link(9));
});

it("does not add the template's integration whose connect ends after the user turned it off", async () => {
  const user = setupUser();
  mockMembers = [slackMember()];
  await renderLoaded({ suggested: SLACK });
  let finishTurnOn: () => void = () => {};
  const serve = fetchSpy.getMockImplementation()!;
  fetchSpy.mockImplementation((input, init) =>
    String(input).endsWith("/enabled")
      ? new Promise<Response>((resolve) => {
          finishTurnOn = () => resolve(serve(input, init));
        })
      : serve(input, init)
  );

  await user.click(
    await screen.findByRole("button", { name: "Connect Slack" })
  );
  refetch([integrationView(), integrationView({ id: 9, name: "Slack" })]);
  await user.click(
    await screen.findByRole("switch", {
      name: "Enable Slack for this automation",
    })
  );
  await user.click(enableSwitch("Slack"));
  const catalogFetches = () =>
    fetchSpy.mock.calls.filter(
      ([input]) => String(input) === SWR_KEYS.chatScheduledTaskCatalog
    ).length;
  const before = catalogFetches();
  await act(async () => finishTurnOn());
  await waitFor(() => expect(catalogFetches()).toBeGreaterThan(before));

  expect(enableSwitch("Slack")).not.toBeChecked();
  await expectSaved(user, link(7));
});

it("offers a retry when the template's integration lookup fails", async () => {
  const user = setupUser();
  const serve = fetchSpy.getMockImplementation()!;
  fetchSpy.mockImplementation((input, init) =>
    String(input) === "/api/integrations"
      ? Promise.resolve(new Response("{}", { status: 403 }))
      : serve(input, init)
  );
  await renderLoaded({ suggested: SLACK });

  const retry = await screen.findByRole("button", { name: "Try again" });
  mockMembers = [slackMember()];
  fetchSpy.mockImplementation(serve);
  await user.click(retry);
  expect(
    await screen.findByRole("button", { name: "Connect Slack" })
  ).toBeVisible();
});

it("adds the template's integration on a new connect after the user turned it off", async () => {
  const user = setupUser();
  mockMembers = [slackMember({ access: makeAccess({ state: "connected" }) })];
  mockData = [integrationView(), integrationView({ id: 9, name: "Slack" })];
  await renderLoaded({ suggested: SLACK });
  await user.click(enableSwitch("Slack"));

  mockMembers = [slackMember()];
  refetch([integrationView()]);
  await user.click(
    await screen.findByRole("button", { name: "Connect Slack" })
  );
  refetch([integrationView(), integrationView({ id: 9, name: "Slack" })]);
  await waitFor(() => expect(enableSwitch("Slack")).toBeChecked());
  await expectSaved(user, link(7), link(9));
});

it("shows no connect row when the template's integration is in the list", async () => {
  mockMembers = [slackMember({ id: 7 })];
  await renderLoaded({ suggested: SLACK });
  await waitFor(() =>
    expect(fetchSpy).toHaveBeenCalledWith("/api/integrations")
  );
  await act(async () => {});
  expect(
    screen.queryByText(/This automation uses Slack/)
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Connect Slack" })
  ).not.toBeInTheDocument();
});

it("says that the template's integration is not available when the user has none", async () => {
  mockMembers = [
    slackMember({ catalog_key: "google_workspace", name: "Google Workspace" }),
  ];
  await renderLoaded({
    suggested: {
      catalogKey: "google_workspace",
      product: "gmail",
      name: "Gmail",
    },
  });
  expect(
    await screen.findByText(
      "This automation uses Gmail, but Gmail is not available to you. Ask an admin to set it up."
    )
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: /^Connect Google/ })
  ).not.toBeInTheDocument();
});

it("shows the template's integration as a row, without the empty state, when the user has none", async () => {
  mockData = [];
  mockMembers = [slackMember()];
  render(<Form suggested={SLACK} />);

  expect(
    await screen.findByText(
      "This automation uses Slack. Connect it so that runs can read from it."
    )
  ).toBeVisible();
  expect(screen.getByRole("button", { name: "Connect Slack" })).toBeVisible();
  expect(
    screen.queryByText("You have no connected integrations.")
  ).not.toBeInTheDocument();
});

it("shows the unavailable template integration as a row, without the empty state", async () => {
  mockData = [];
  mockMembers = [];
  render(<Form suggested={SLACK} />);

  expect(
    await screen.findByText(
      "This automation uses Slack, but Slack is not available to you. Ask an admin to set it up."
    )
  ).toBeVisible();
  expect(
    screen.queryByText("You have no connected integrations.")
  ).not.toBeInTheDocument();
});
