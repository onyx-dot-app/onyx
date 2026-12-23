import { render, screen, waitFor, within } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import { toast } from "@opal/layouts";
import CustomizeAgentPage from "@/sections/customize/CustomizeAgentPage";
import messages from "@/i18n/messages/en.json";

const copy = messages.agents.page;

let mockPathname = "/app/customize/agents/7";
let mockSearch = "";
const mockReplace = jest.fn();
let mockEnterpriseTier = true;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => mockPathname,
  useSearchParams: () => new URLSearchParams(mockSearch),
  useRouter: () => ({
    push: jest.fn(),
    replace: mockReplace,
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
}));

// The app shell provides the recent files, which an editor's form reads.
jest.mock("@/lib/projects/providers", () => ({
  ...jest.requireActual("@/lib/projects/providers"),
  useProjectsContext: () => ({ allRecentFiles: [], beginUpload: jest.fn() }),
}));

jest.mock("@/lib/tiers/hooks", () => ({
  ...jest.requireActual("@/lib/tiers/hooks"),
  useTierAtLeast: () => mockEnterpriseTier,
}));

const agent = {
  id: 7,
  name: "Support agent",
  description: "Answers support questions",
  is_public: true,
  installation_policy: "AVAILABLE",
  builtin_persona: false,
  owner: { id: "user-1", email: "owner@example.com" },
  owner_group: null,
  document_sets: [],
  tools: [],
  user_file_ids: [],
  hierarchy_nodes: [],
  attached_documents: [],
  starter_messages: [],
  system_prompt: null,
  task_prompt: "",
  users: [],
  groups: [],
  group_shares: [],
  labels: [],
  integrations: [
    { integration_id: 1, integration_name: "Linear", action_settings: {} },
    { integration_id: 2, integration_name: "Jira", action_settings: {} },
  ],
};

afterEach(() => {
  mockPathname = "/app/customize/agents/7";
  mockSearch = "";
  mockEnterpriseTier = true;
  mockReplace.mockReset();
  jest.restoreAllMocks();
  // A tab change writes the URL, which the next test would start from.
  window.history.replaceState(null, "", "/");
});

test("names the agent's integrations the viewer cannot use", async () => {
  mockFetch({
    "/api/persona/7": agent,
    "/api/integrations": [
      makeMemberIntegration({ id: 1, name: "Linear" }),
      makeMemberIntegration({
        id: 2,
        name: "Jira",
        access: makeAccess({ reason: "no_access" }),
      }),
    ],
  });
  render(<CustomizeAgentPage agentId={7} />);

  expect(await screen.findByText(copy.unusable.label)).toBeVisible();
  expect(
    screen.getByText(copy.unusable.value.replace("{names}", "Jira"))
  ).toBeVisible();
});

test("shows no warning when the viewer can use every integration", async () => {
  mockFetch({
    "/api/persona/7": agent,
    "/api/integrations": [
      makeMemberIntegration({ id: 1, name: "Linear" }),
      makeMemberIntegration({ id: 2, name: "Jira" }),
    ],
  });
  render(<CustomizeAgentPage agentId={7} />);

  expect(await screen.findByText("Jira")).toBeVisible();
  expect(screen.getByText("Linear")).toBeVisible();
  expect(screen.queryByText(copy.unusable.label)).not.toBeInTheDocument();
});

const linear = [makeMemberIntegration({ id: 1, name: "Linear" })];

test("has no API tab", async () => {
  mockFetch({ "/api/persona/7": agent, "/api/integrations": linear });
  render(<CustomizeAgentPage agentId={7} />);

  expect(await screen.findByRole("tab", { name: "Overview" })).toBeVisible();
  expect(
    screen.queryByRole("tab", { name: "Use with the API" })
  ).not.toBeInTheDocument();
});

test("shows the avatar read-only to a user who cannot edit the agent", async () => {
  mockFetch({ "/api/persona/7": agent, "/api/integrations": linear });
  render(<CustomizeAgentPage agentId={7} />);

  const title = await screen.findByLabelText("admin-page-title");
  // The default avatar shows the name's first letter.
  expect(within(title).getByText("S")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: copy.avatar.change })
  ).not.toBeInTheDocument();
});

test("an editor picks an icon in the header and it saves at once", async () => {
  const fetchMock = mockFetch({
    "/api/persona/7": { ...agent, permissions: { edit: true } },
    "/api/integrations": linear,
    "PATCH /api/persona/7/avatar": null,
  });
  render(<CustomizeAgentPage agentId={7} />);

  await userEvent.click(
    await screen.findByRole("button", { name: copy.avatar.change })
  );
  await userEvent.click(await screen.findByRole("button", { name: "Info" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", "/api/persona/7/avatar")).toEqual({
      uploaded_image_id: null,
      icon_name: "Info",
    })
  );
  // Only the avatar route: a whole-agent save could clear hidden fields.
  expect(
    fetchMock.mock.calls.some(
      ([input, init]) =>
        String(input) === "/api/persona/7" && init?.method === "PATCH"
    )
  ).toBe(false);
});

const skillsCopy = messages.skills;

test.each([
  [
    "an organization agent",
    { is_public: true, installation_policy: "AVAILABLE" },
    skillsCopy.installationPolicy.AVAILABLE.label,
  ],
  [
    "an organization agent that is on by default",
    { is_public: true, installation_policy: "DEFAULT" },
    skillsCopy.installationPolicy.DEFAULT.label,
  ],
  [
    "a private agent shared with people",
    {
      is_public: false,
      users: [{ id: "u2", email: "b@example.com" }],
      groups: [],
    },
    skillsCopy.adminTable.shared,
  ],
  [
    "a private agent shared with no one",
    { is_public: false, users: [], groups: [] },
    skillsCopy.adminTable.private,
  ],
])(
  "names the audience of %s as a skill's page does",
  async (_, fields, label) => {
    mockFetch({
      "/api/persona/7": { ...agent, users: [], groups: [], ...fields },
      "/api/integrations": linear,
    });
    render(<CustomizeAgentPage agentId={7} />);

    expect(
      await screen.findByText(skillsCopy.adminTable.columns.audience)
    ).toBeVisible();
    expect(screen.getByText(label)).toBeVisible();
  }
);

const STATS_PATH = "/api/analytics/assistant/7/stats";

/** The agent's routes, and the stats of any date range. */
function mockAgentAndStats(over: Record<string, unknown> = {}) {
  const routes = mockFetch({
    "/api/persona/7": { ...agent, ...over },
    "/api/integrations": linear,
  });
  const routed = routes.getMockImplementation();
  routes.mockImplementation(async (input, init) => {
    if (String(input).startsWith(`${STATS_PATH}?`))
      return new Response(
        JSON.stringify({
          // No days, so the chart shows its empty state: jsdom cannot
          // measure a drawn chart.
          daily_stats: [],
          total_messages: 1234,
          total_unique_users: 5,
        })
      );
    return routed!(input, init);
  });
  return routes;
}

const statsCopy = messages.admin.agentStats;

test("shows the agent's stats on its Activity tab", async () => {
  mockSearch = "tab=activity";
  const fetchMock = mockAgentAndStats({ permissions: { view_stats: true } });
  render(<CustomizeAgentPage agentId={7} />);

  expect(
    await screen.findByRole("tab", { name: copy.tabs.activity, selected: true })
  ).toBeVisible();
  expect(await screen.findByText("1,234")).toBeVisible();
  expect(screen.getByText(statsCopy.totalMessages.label)).toBeVisible();
  expect(
    fetchMock.mock.calls.some(([input]) =>
      String(input).startsWith(`${STATS_PATH}?start=`)
    )
  ).toBe(true);
});

test("a tab change puts the tab in the URL of the agent's page", async () => {
  mockAgentAndStats({ permissions: { view_stats: true } });
  render(<CustomizeAgentPage agentId={7} />);

  await userEvent.click(
    await screen.findByRole("tab", { name: copy.tabs.activity })
  );
  expect(mockReplace).toHaveBeenCalledWith(
    "/app/customize/agents/7?tab=activity",
    expect.anything()
  );
});

test("the admin panel's Activity tab stays in the admin panel", async () => {
  mockPathname = "/admin/agents/7";
  mockAgentAndStats({ permissions: { view_stats: true } });
  render(<CustomizeAgentPage agentId={7} from="admin" />);

  await userEvent.click(
    await screen.findByRole("tab", { name: copy.tabs.activity })
  );
  expect(mockReplace).toHaveBeenCalledWith(
    "/admin/agents/7?tab=activity",
    expect.anything()
  );
});

test.each([
  ["without permission to view the stats", { edit: true }, true],
  ["below the enterprise tier", { view_stats: true }, false],
])(
  "has no Activity tab %s",
  async (_case, permissions: Record<string, boolean>, enterpriseTier) => {
    mockEnterpriseTier = enterpriseTier;
    mockSearch = "tab=activity";
    const fetchMock = mockAgentAndStats({ permissions });
    render(<CustomizeAgentPage agentId={7} />);

    expect(
      await screen.findByRole("tab", { name: "Overview", selected: true })
    ).toBeVisible();
    expect(
      screen.queryByRole("tab", { name: copy.tabs.activity })
    ).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([input]) =>
        String(input).startsWith(STATS_PATH)
      )
    ).toBe(false);
  }
);

test("the admin menu has no stats item", async () => {
  mockPathname = "/admin/agents/7";
  mockAgentAndStats({
    is_listed: true,
    permissions: { view_stats: true, list: true },
  });
  render(<CustomizeAgentPage agentId={7} from="admin" />);

  await userEvent.click(
    await screen.findByRole("button", {
      name: `More actions for ${agent.name}`,
    })
  );
  expect(
    await screen.findByRole("menuitem", {
      name: messages.admin.agents.rowActions.unlistItem.title,
    })
  ).toBeVisible();
  expect(
    screen.queryByRole("menuitem", { name: /stats/i })
  ).not.toBeInTheDocument();
});

test("the admin page's gear opens edit mode in the admin panel", async () => {
  mockPathname = "/admin/agents/7";
  mockAgentAndStats({ permissions: { edit: true } });
  render(<CustomizeAgentPage agentId={7} from="admin" />);

  await userEvent.click(
    await screen.findByRole("button", { name: "Edit agent" })
  );
  expect(mockReplace).toHaveBeenCalledWith(
    "/admin/agents/7?tab=overview&edit=1",
    expect.anything()
  );
});

test("Edit keeps the user on the Activity tab", async () => {
  mockSearch = "tab=activity";
  mockAgentAndStats({ permissions: { edit: true, view_stats: true } });
  render(<CustomizeAgentPage agentId={7} />);

  await userEvent.click(
    await screen.findByRole("button", { name: "Edit agent" })
  );
  expect(mockReplace).toHaveBeenCalledWith(
    "/app/customize/agents/7?tab=activity&edit=1",
    expect.anything()
  );
});

const editCopy = copy.edit;

/** The agent's routes for an editor, with the partial save. */
function mockEditor(
  over: Record<string, unknown> = {},
  save: unknown = { id: 7 }
) {
  return mockFetch({
    "/api/persona/7": {
      ...agent,
      // The editor cannot use the agent's model, so the page has none.
      default_model_configuration_id: null,
      system_prompt: "Old instructions",
      permissions: { edit: true },
      ...over,
    },
    "/api/integrations": linear,
    "PATCH /api/persona/7/fields": save,
  });
}

/** The tab on show. In edit mode every tab stays mounted, hidden by a CSS
 * class that the test DOM does not apply, so the active state tells it. */
async function shownTab(tab = /./): Promise<HTMLElement> {
  let panel: HTMLElement | null = null;
  await waitFor(() => {
    panel = document.querySelector<HTMLElement>(
      '[role="tabpanel"][data-state="active"]'
    );
    expect(panel?.id).toMatch(tab);
  });
  return panel!;
}

function field<T extends HTMLElement>(panel: HTMLElement, selector: string): T {
  const element = panel.querySelector<T>(selector);
  if (!element) throw new Error(`No ${selector} on the tab`);
  return element;
}

function saveCalls(fetchMock: jest.SpyInstance) {
  return fetchMock.mock.calls.filter(
    ([input, init]) =>
      String(input) === "/api/persona/7/fields" && init?.method === "PATCH"
  );
}

test("edits on two tabs save together in one request, with no dialog between tabs", async () => {
  mockSearch = "tab=overview&edit=1";
  const fetchMock = mockEditor();
  render(<CustomizeAgentPage agentId={7} />);

  const overview = await shownTab();
  await userEvent.clear(field(overview, "textarea[name='description']"));
  await userEvent.type(
    field(overview, "textarea[name='description']"),
    "Answers billing questions"
  );
  await userEvent.click(screen.getByRole("tab", { name: /^Instructions/ }));
  const instructions = await shownTab(/instructions$/);
  await userEvent.type(
    field(instructions, "textarea[name='instructions']"),
    " more"
  );
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  // The Overview tab has a dot for its unsaved change.
  expect(
    screen.getByRole("tab", {
      name: new RegExp(`^${copy.tabs.overview}.*${editCopy.unsaved}`),
    })
  ).toBeVisible();

  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));

  await waitFor(() => expect(saveCalls(fetchMock)).toHaveLength(1));
  expect(requestBody(fetchMock, "PATCH", "/api/persona/7/fields")).toEqual({
    description: "Answers billing questions",
    system_prompt: "Old instructions more",
  });
});

test("Cancel with unsaved changes on another tab asks first", async () => {
  mockSearch = "tab=overview&edit=1";
  mockEditor();
  render(<CustomizeAgentPage agentId={7} />);

  await userEvent.type(
    field(await shownTab(), "input[name='starter_messages.0']"),
    "Hi"
  );
  await userEvent.click(screen.getByRole("tab", { name: /^Instructions/ }));
  await shownTab(/instructions$/);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: editCopy.cancel }));

  expect(await screen.findByRole("dialog")).toBeVisible();
});

test("Save with an error on another tab shows that tab and its field", async () => {
  mockSearch = "tab=overview&edit=1";
  // The second starter gets the error, so the focus must find that one.
  const fetchMock = mockEditor({
    starter_messages: [{ name: "First", message: "First" }],
  });
  render(<CustomizeAgentPage agentId={7} />);

  const overview = await shownTab();
  const starter = field<HTMLInputElement>(
    overview,
    "input[name='starter_messages.1']"
  );
  await userEvent.click(starter);
  await userEvent.paste("x".repeat(201));
  await userEvent.click(screen.getByRole("tab", { name: /^Instructions/ }));
  await shownTab(/instructions$/);
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));

  await waitFor(() =>
    expect(
      screen.getByRole("tab", { name: /^Overview/, selected: true })
    ).toBeVisible()
  );
  await waitFor(() => expect(starter).toHaveFocus());
  expect(saveCalls(fetchMock)).toHaveLength(0);
});

test("a failed save keeps edit mode and the draft of every tab", async () => {
  mockSearch = "tab=overview&edit=1";
  const failure = jest.spyOn(toast, "error");
  mockEditor({}, () => new Response('{"detail":"down"}', { status: 500 }));
  render(<CustomizeAgentPage agentId={7} />);

  const starter = field<HTMLInputElement>(
    await shownTab(),
    "input[name='starter_messages.0']"
  );
  await userEvent.type(starter, "Hi");
  await userEvent.click(screen.getByRole("tab", { name: /^Instructions/ }));
  const instructions = field<HTMLTextAreaElement>(
    await shownTab(/instructions$/),
    "textarea[name='instructions']"
  );
  await userEvent.type(instructions, " more");
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));

  await waitFor(() => expect(failure).toHaveBeenCalled());
  expect(screen.getByRole("button", { name: editCopy.save })).toBeVisible();
  expect(instructions).toHaveValue("Old instructions more");
  expect(starter).toHaveValue("Hi");
});

test("a reader gets no Edit", async () => {
  mockSearch = "tab=instructions&edit=1";
  mockFetch({ "/api/persona/7": agent, "/api/integrations": linear });
  render(<CustomizeAgentPage agentId={7} />);

  expect(
    await screen.findByRole("tab", { name: "Instructions", selected: true })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: editCopy.save })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Edit agent" })
  ).not.toBeInTheDocument();
});

test("a reload during edit mode does not send another editor's change", async () => {
  mockSearch = "tab=overview&edit=1";
  let loads = 0;
  const fetchMock = mockFetch({
    "/api/persona/7": () => ({
      ...agent,
      default_model_configuration_id: null,
      permissions: { edit: true },
      // Another editor changes the description after edit mode opens.
      description: loads++ === 0 ? "Old" : "New",
    }),
    "/api/integrations": linear,
    "PATCH /api/persona/7/avatar": null,
    "PATCH /api/persona/7/fields": { id: 7 },
  });
  render(<CustomizeAgentPage agentId={7} />);

  await userEvent.type(
    field(await shownTab(), "input[name='starter_messages.0']"),
    "Hi"
  );
  // The avatar saves at once and reloads the agent during edit mode.
  await userEvent.click(
    screen.getByRole("button", { name: copy.avatar.change })
  );
  await userEvent.click(await screen.findByRole("button", { name: "Info" }));
  await waitFor(() => expect(loads).toBeGreaterThan(1));
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", "/api/persona/7/fields")).toEqual({
      starter_messages: [{ message: "Hi", name: "Hi" }],
    })
  );
});

test("an id that is not a number shows that the agent is not found", async () => {
  mockFetch({});
  render(<CustomizeAgentPage agentId={Number("abc")} />);

  expect(
    await screen.findByText(
      "This agent is not available to you, or it was removed."
    )
  ).toBeVisible();
});

test("a save whose reload fails says so", async () => {
  mockSearch = "tab=instructions&edit=1";
  const warning = jest.spyOn(toast, "warning");
  let loads = 0;
  mockFetch({
    "/api/persona/7": () =>
      loads++ === 0
        ? {
            ...agent,
            default_model_configuration_id: null,
            system_prompt: "Old instructions",
            permissions: { edit: true },
          }
        : new Response("down", { status: 500 }),
    "/api/integrations": linear,
    "PATCH /api/persona/7/fields": { id: 7 },
  });
  render(<CustomizeAgentPage agentId={7} />);

  await userEvent.type(
    field(await shownTab(), "textarea[name='instructions']"),
    " more"
  );
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));

  await waitFor(() =>
    expect(warning).toHaveBeenCalledWith(editCopy.reloadFailed)
  );
});

test("a slow save from a closed edit session does not close a new one", async () => {
  mockSearch = "tab=instructions&edit=1";
  window.history.replaceState(
    null,
    "",
    "/app/customize/agents/7?tab=instructions&edit=1"
  );
  const success = jest.spyOn(toast, "success");
  let finishSave: (value: unknown) => void = () => undefined;
  const fetchMock = mockEditor(
    {},
    () =>
      new Promise((resolve) => {
        finishSave = resolve;
      })
  );
  const first = render(<CustomizeAgentPage agentId={7} />);
  await userEvent.type(
    field(await shownTab(), "textarea[name='instructions']"),
    " more"
  );
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));
  await waitFor(() => expect(saveCalls(fetchMock)).toHaveLength(1));
  // The user leaves while the save runs, then opens edit mode again.
  first.unmount();
  render(<CustomizeAgentPage agentId={7} />);
  const textarea = field<HTMLTextAreaElement>(
    await shownTab(),
    "textarea[name='instructions']"
  );
  await userEvent.type(textarea, " again");

  finishSave({ id: 7 });

  // The old session's save ends; then it would close edit mode.
  await waitFor(() => expect(success).toHaveBeenCalledWith(editCopy.saved));
  expect(screen.getByRole("button", { name: editCopy.save })).toBeVisible();
  expect(textarea).toHaveValue("Old instructions again");
});

test("a change made while a save runs keeps edit mode open", async () => {
  mockSearch = "tab=instructions&edit=1";
  window.history.replaceState(
    null,
    "",
    "/app/customize/agents/7?tab=instructions&edit=1"
  );
  const success = jest.spyOn(toast, "success");
  let finishSave: (value: unknown) => void = () => undefined;
  const fetchMock = mockEditor(
    {},
    () =>
      new Promise((resolve) => {
        finishSave = resolve;
      })
  );
  render(<CustomizeAgentPage agentId={7} />);

  const textarea = field<HTMLTextAreaElement>(
    await shownTab(),
    "textarea[name='instructions']"
  );
  await userEvent.type(textarea, " more");
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));
  await waitFor(() => expect(saveCalls(fetchMock)).toHaveLength(1));
  await userEvent.type(textarea, " again");
  finishSave({ id: 7 });

  await waitFor(() => expect(success).toHaveBeenCalledWith(editCopy.saved));
  expect(screen.getByRole("button", { name: editCopy.save })).toBeVisible();
  expect(textarea).toHaveValue("Old instructions more again");
});

test("the Settings tab says when the agent's model did not load", async () => {
  mockSearch = "tab=settings";
  mockFetch({
    "/api/persona/7": { ...agent, default_model_configuration_id: 3 },
    "/api/integrations": linear,
    "/api/llm/persona/7/providers": new Response("down", { status: 500 }),
    "/api/persona/labels": [],
  });
  render(<CustomizeAgentPage agentId={7} />);

  expect(await screen.findByText(copy.settings.modelLoadFailed)).toBeVisible();
});

test("a value set back while a save runs is saved by the next save", async () => {
  mockSearch = "tab=instructions&edit=1";
  window.history.replaceState(
    null,
    "",
    "/app/customize/agents/7?tab=instructions&edit=1"
  );
  const success = jest.spyOn(toast, "success");
  let finishSave: (value: unknown) => void = () => undefined;
  let saves = 0;
  const fetchMock = mockEditor({}, () =>
    saves++ === 0
      ? new Promise((resolve) => {
          finishSave = resolve;
        })
      : { id: 7 }
  );
  render(<CustomizeAgentPage agentId={7} />);

  const textarea = field<HTMLTextAreaElement>(
    await shownTab(),
    "textarea[name='instructions']"
  );
  await userEvent.type(textarea, " more");
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));
  await waitFor(() => expect(saveCalls(fetchMock)).toHaveLength(1));
  // The user sets the field back to its stored value while the save runs.
  await userEvent.clear(textarea);
  await userEvent.type(textarea, "Old instructions");
  finishSave({ id: 7 });
  await waitFor(() => expect(success).toHaveBeenCalledWith(editCopy.saved));

  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));

  await waitFor(() => expect(saveCalls(fetchMock)).toHaveLength(2));
  const [, second] = saveCalls(fetchMock);
  expect(JSON.parse(String(second?.[1]?.body))).toEqual({
    system_prompt: "Old instructions",
  });
});
