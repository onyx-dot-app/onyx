import {
  deferred,
  render,
  screen,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { uploadFile } from "@/lib/agents/svc";
import { act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import CustomizeAgentPage from "@/sections/customize/CustomizeAgentPage";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import messages from "@/i18n/messages/en.json";

const copy = messages.agents.page;

jest.mock("@/lib/agents/svc", () => {
  const actual =
    jest.requireActual<typeof import("@/lib/agents/svc")>("@/lib/agents/svc");
  return { ...actual, uploadFile: jest.fn(actual.uploadFile) };
});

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

const linear = [makeMemberIntegration({ id: 1, name: "Linear" })];
const STATS_PATH = "/api/analytics/assistant/7/stats";
/** An editor's agent; the editor cannot use its model, so it has none. */
const EDITOR = {
  default_model_configuration_id: null,
  system_prompt: "Old instructions",
  permissions: { edit: true },
};

/** Renders agent 7's page: the agent with `over`, the viewer's
 * integrations, the stats of any date range, and `routes`. `search` is the
 * page's query; `admin` opens the page under Admin → Agents. `extra`
 * renders beside the page, in the same SWR cache. */
function open({
  over = {},
  routes = {},
  search,
  admin = false,
  extra,
}: {
  over?: Record<string, unknown>;
  routes?: Parameters<typeof mockFetch>[0];
  search?: string;
  admin?: boolean;
  extra?: React.ReactNode;
} = {}) {
  if (search !== undefined) mockSearch = search;
  if (admin) mockPathname = "/admin/agents/7";
  const fetchMock = mockFetch({
    "/api/persona/7": { ...agent, ...over },
    "/api/integrations": linear,
    ...routes,
  });
  const routed = fetchMock.getMockImplementation();
  fetchMock.mockImplementation(async (input, init) => {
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
  const view = render(
    <>
      <CustomizeAgentPage agentId={7} from={admin ? "admin" : undefined} />
      {extra}
    </>
  );
  return { fetchMock, ...view };
}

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
  open({
    routes: {
      "/api/integrations": [
        makeMemberIntegration({ id: 1, name: "Linear" }),
        makeMemberIntegration({
          id: 2,
          name: "Jira",
          access: makeAccess({ reason: "no_access" }),
        }),
      ],
    },
  });

  expect(await screen.findByText(copy.unusable.label)).toBeVisible();
  expect(
    screen.getByText(copy.unusable.value.replace("{names}", "Jira"))
  ).toBeVisible();
});

test("shows no warning when the viewer can use every integration", async () => {
  open({
    routes: {
      "/api/integrations": [
        makeMemberIntegration({ id: 1, name: "Linear" }),
        makeMemberIntegration({ id: 2, name: "Jira" }),
      ],
    },
  });

  expect(await screen.findByText("Jira")).toBeVisible();
  expect(screen.getByText("Linear")).toBeVisible();
  expect(screen.queryByText(copy.unusable.label)).not.toBeInTheDocument();
});

const PAGED_ADMIN_AGENTS = `${SWR_KEYS.adminAgents}?page_num=0`;

function AdminPage() {
  useSWR(PAGED_ADMIN_AGENTS, errorHandlingFetcher);
  return null;
}

test("an editor picks an icon in the header; it saves at once and reloads the paged admin list", async () => {
  let pageLoads = 0;
  const { fetchMock } = open({
    over: { permissions: { edit: true } },
    routes: {
      "PATCH /api/persona/7/fields": null,
      [PAGED_ADMIN_AGENTS]: () => {
        pageLoads += 1;
        return { items: [], total_items: 0 };
      },
    },
    extra: <AdminPage />,
  });
  await waitFor(() => expect(pageLoads).toBe(1));

  await userEvent.click(
    await screen.findByRole("button", { name: copy.avatar.change })
  );
  await userEvent.click(await screen.findByRole("button", { name: "Info" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", "/api/persona/7/fields")).toEqual({
      uploaded_image_id: null,
      icon_name: "Info",
    })
  );
  // Only the avatar fields: a whole-agent save could clear hidden fields.
  expect(
    fetchMock.mock.calls.some(
      ([input, init]) =>
        String(input) === "/api/persona/7" && init?.method === "PATCH"
    )
  ).toBe(false);
  await waitFor(() => expect(pageLoads).toBe(2));
});

test("a newer icon pick saves after an earlier save ends, so the newer icon stays", async () => {
  const first = deferred<null>();
  const bodies: unknown[] = [];
  let calls = 0;
  open({
    over: { permissions: { edit: true } },
    routes: {
      "PATCH /api/persona/7/fields": (init?: RequestInit) => {
        bodies.push(JSON.parse(String(init?.body)));
        calls += 1;
        return calls === 1 ? first.promise : null;
      },
    },
  });
  const pick = async (icon: string) => {
    await userEvent.click(
      await screen.findByRole("button", { name: copy.avatar.change })
    );
    await userEvent.click(await screen.findByRole("button", { name: icon }));
  };

  await pick("Info");
  await waitFor(() => expect(bodies).toHaveLength(1));
  await pick("QuestionMark");
  // The second save waits for the first.
  expect(bodies).toHaveLength(1);

  await act(async () => first.resolve(null));
  await waitFor(() => expect(bodies).toHaveLength(2));
  expect(bodies).toEqual([
    { uploaded_image_id: null, icon_name: "Info" },
    { uploaded_image_id: null, icon_name: "QuestionMark" },
  ]);
});

test("a failed load says so and is not a missing agent", async () => {
  open({ routes: { "/api/persona/7": new Response("{}", { status: 500 }) } });

  expect(await screen.findByText(copy.loadFailed)).toBeVisible();
  expect(screen.queryByText(/is not available to you/)).not.toBeInTheDocument();
});

test("an agent the server does not find is not available", async () => {
  open({ routes: { "/api/persona/7": new Response("{}", { status: 404 }) } });

  expect(await screen.findByText(/is not available to you/)).toBeVisible();
});

function imageFile(): File {
  return new File(["png"], "avatar.png", { type: "image/png" });
}

test("an upload that ends after a newer icon pick saves only the icon", async () => {
  const upload = deferred<string | null>();
  jest.mocked(uploadFile).mockReturnValueOnce(upload.promise);
  const { fetchMock, container } = open({
    over: { permissions: { edit: true } },
    routes: { "PATCH /api/persona/7/fields": null },
  });
  await screen.findByRole("button", { name: copy.avatar.change });

  await userEvent.upload(
    container.querySelector<HTMLInputElement>('input[type="file"]')!,
    imageFile()
  );
  await userEvent.click(
    screen.getByRole("button", { name: copy.avatar.change })
  );
  await userEvent.click(await screen.findByRole("button", { name: "Info" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", "/api/persona/7/fields")).toEqual({
      uploaded_image_id: null,
      icon_name: "Info",
    })
  );
  // The upload's handler goes on as soon as the upload resolves.
  await act(async () => upload.resolve("image-1"));

  expect(
    fetchMock.mock.calls.filter(
      ([input, init]) =>
        String(input) === "/api/persona/7/fields" && init?.method === "PATCH"
    )
  ).toHaveLength(1);
});

test("an upload that fails on the network says so and saves nothing", async () => {
  const toastError = jest.spyOn(toast, "error").mockReturnValue("toast-id");
  const { fetchMock, container } = open({
    over: { permissions: { edit: true } },
    routes: {
      "POST /api/admin/persona/upload-image": () => {
        throw new TypeError("Failed to fetch");
      },
    },
  });
  await screen.findByRole("button", { name: copy.avatar.change });

  await userEvent.upload(
    container.querySelector<HTMLInputElement>('input[type="file"]')!,
    imageFile()
  );

  await waitFor(() =>
    expect(toastError).toHaveBeenCalledWith(copy.avatar.saveFailed)
  );
  expect(
    fetchMock.mock.calls.some(
      ([input]) => String(input) === "/api/persona/7/fields"
    )
  ).toBe(false);
});

const skillsCopy = messages.skills;

test.each([
  [
    "an organization agent",
    {
      is_public: true,
      sharing_status: "PUBLIC",
      installation_policy: "AVAILABLE",
    },
    skillsCopy.installationPolicy.AVAILABLE.label,
  ],
  [
    "an organization agent that is on by default",
    {
      is_public: true,
      sharing_status: "PUBLIC",
      installation_policy: "DEFAULT",
    },
    skillsCopy.installationPolicy.DEFAULT.label,
  ],
  [
    "a private agent shared with people",
    {
      is_public: false,
      sharing_status: "SHARED",
      users: [{ id: "u2", email: "b@example.com" }],
      groups: [],
    },
    skillsCopy.adminTable.shared,
  ],
  [
    "a private agent that a group owns",
    {
      is_public: false,
      sharing_status: "SHARED",
      owner: null,
      owner_group: { id: 3, name: "Support" },
      users: [],
      groups: [],
    },
    skillsCopy.adminTable.shared,
  ],
  [
    "a private agent shared with no one",
    { is_public: false, sharing_status: "PRIVATE", users: [], groups: [] },
    skillsCopy.adminTable.private,
  ],
])(
  "names the audience of %s as a skill's page does",
  async (_, fields, label) => {
    open({ over: { users: [], groups: [], ...fields } });

    expect(
      await screen.findByText(skillsCopy.adminTable.columns.audience)
    ).toBeVisible();
    expect(screen.getByText(label)).toBeVisible();
  }
);

const statsCopy = messages.admin.agentStats;

test("shows the agent's stats on its Activity tab", async () => {
  const { fetchMock } = open({
    over: { permissions: { view_stats: true } },
    search: "tab=activity",
  });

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

test.each([
  [
    "a tab change puts the tab in the agent page's URL",
    { view_stats: true },
    false,
    undefined,
    "tab",
    copy.tabs.activity,
    "/app/customize/agents/7?tab=activity",
  ],
  [
    "the admin panel's Activity tab stays in the admin panel",
    { view_stats: true },
    true,
    undefined,
    "tab",
    copy.tabs.activity,
    "/admin/agents/7?tab=activity",
  ],
  [
    "the admin page's gear opens edit mode in the admin panel",
    { edit: true },
    true,
    undefined,
    "button",
    "Edit agent",
    "/admin/agents/7?tab=overview&edit=1",
  ],
  [
    "Edit keeps the user on the Activity tab",
    { edit: true, view_stats: true },
    false,
    "tab=activity",
    "button",
    "Edit agent",
    "/app/customize/agents/7?tab=activity&edit=1",
  ],
] as const)("%s", async (_, permissions, admin, search, role, name, url) => {
  open({ over: { permissions }, admin, search });

  await userEvent.click(await screen.findByRole(role, { name }));
  expect(mockReplace).toHaveBeenCalledWith(url, expect.anything());
});

test.each([
  ["without permission to view the stats", { edit: true }, true],
  ["below the enterprise tier", { view_stats: true }, false],
])(
  "has no Activity tab %s",
  async (_case, permissions: Record<string, boolean>, enterpriseTier) => {
    mockEnterpriseTier = enterpriseTier;
    const { fetchMock } = open({
      search: "tab=activity",
      over: { permissions },
    });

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

test.each([
  ["did not load", undefined, messages.agents.editor.actions.loadFailed],
  [
    "loaded without the tool",
    [],
    messages.agents.editor.actions.webSearch.unavailable.tooltip,
  ],
])(
  "an unavailable tool says why: the tool list %s",
  async (_, toolList, reason) => {
    open({
      search: "tab=tools&edit=1",
      over: EDITOR,
      routes:
        toolList === undefined
          ? {}
          : { "/api/tool": toolList, "/api/integrations/agent-catalog": [] },
    });

    await userEvent.hover(
      await screen.findByText(messages.agents.editor.actions.webSearch.title)
    );
    expect(await screen.findAllByText(reason)).not.toHaveLength(0);
  }
);

test("a tab shows only what is set: no row says None or Off", async () => {
  open({ search: "tab=instructions" });

  expect(
    await screen.findByText(messages.agents.page.nothingSet)
  ).toBeVisible();
  expect(screen.queryByText("None")).not.toBeInTheDocument();
  expect(screen.queryByText("Off")).not.toBeInTheDocument();
});

test("for an editor too, Chat is the page's one filled button", async () => {
  open({ over: { permissions: { edit: true } } });

  const chat = await screen.findByRole("button", {
    name: messages.agents.modals.viewer.links.chat,
  });
  expect(chat).toHaveAttribute("data-interactive-prominence", "primary");
  expect(
    document.querySelectorAll('[data-interactive-prominence="primary"]')
  ).toHaveLength(1);
});

const editCopy = copy.edit;

/** Edit mode on `search`, for an editor, with the partial save. */
function openEditor(
  search: string,
  over: Record<string, unknown> = {},
  save: unknown = { id: 7 }
) {
  return open({
    search,
    over: { ...EDITOR, ...over },
    routes: { "PATCH /api/persona/7/fields": save },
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
  const { fetchMock } = openEditor("tab=overview&edit=1");

  const overview = await shownTab();
  // Pasted, not typed key by key: each key renders every tab of the editor,
  // which a slow test machine takes longer than the test's time limit for.
  await userEvent.clear(field(overview, "textarea[name='description']"));
  await userEvent.paste("Answers billing questions");
  await userEvent.click(screen.getByRole("tab", { name: /^Instructions/ }));
  const instructions = await shownTab(/instructions$/);
  await userEvent.click(field(instructions, "textarea[name='instructions']"));
  await userEvent.keyboard("{End}");
  await userEvent.paste(" more");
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
  openEditor("tab=overview&edit=1");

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
  // The second starter gets the error, so the focus must find that one.

  const { fetchMock } = openEditor("tab=overview&edit=1", {
    starter_messages: [{ name: "First", message: "First" }],
  });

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

test("a reader gets no Edit, a read-only avatar and Chat as the main button", async () => {
  open({ search: "tab=instructions&edit=1" });

  expect(
    await screen.findByRole("tab", { name: "Instructions", selected: true })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: editCopy.save })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Edit agent" })
  ).not.toBeInTheDocument();
  // The default avatar shows the name's first letter.
  const title = screen.getByLabelText("admin-page-title");
  expect(within(title).getByText("S")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: copy.avatar.change })
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", {
      name: messages.agents.modals.viewer.links.chat,
    })
  ).toHaveAttribute("data-interactive-prominence", "primary");
});

test("a reload during edit mode does not send another editor's change", async () => {
  let loads = 0;
  const { fetchMock } = open({
    search: "tab=overview&edit=1",
    routes: {
      "/api/persona/7": () => ({
        ...agent,
        ...EDITOR,
        // Another editor changes the description after edit mode opens.
        description: loads++ === 0 ? "Old" : "New",
      }),
      "PATCH /api/persona/7/fields": { id: 7 },
    },
  });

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

  // The avatar and the edit save share the fields route: the avatar first,
  // then only the editor's own change.
  const fieldSaves = () =>
    fetchMock.mock.calls
      .filter(
        ([input, init]) =>
          String(input) === "/api/persona/7/fields" && init?.method === "PATCH"
      )
      .map(([, init]) => JSON.parse(String(init?.body)));
  await waitFor(() => expect(fieldSaves()).toHaveLength(2));
  expect(fieldSaves()).toEqual([
    { uploaded_image_id: null, icon_name: "Info" },
    { starter_messages: [{ message: "Hi", name: "Hi" }] },
  ]);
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
  const warning = jest.spyOn(toast, "warning");
  let loads = 0;
  open({
    search: "tab=instructions&edit=1",
    routes: {
      "/api/persona/7": () =>
        loads++ === 0
          ? { ...agent, ...EDITOR }
          : new Response("down", { status: 500 }),
      "PATCH /api/persona/7/fields": { id: 7 },
    },
  });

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
  window.history.replaceState(
    null,
    "",
    "/app/customize/agents/7?tab=instructions&edit=1"
  );
  const success = jest.spyOn(toast, "success");
  let finishSave: (value: unknown) => void = () => undefined;
  const first = openEditor(
    "tab=instructions&edit=1",
    {},
    () =>
      new Promise((resolve) => {
        finishSave = resolve;
      })
  );
  const { fetchMock } = first;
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

test("the Instructions tab keeps the instructions' line breaks", async () => {
  open({
    over: { system_prompt: "First rule.\n\n- Second rule" },
    search: "tab=instructions",
  });

  const text = await screen.findByText(/First rule\./);
  expect(text).toHaveClass("whitespace-pre-wrap");
  expect(text.textContent).toBe("First rule.\n\n- Second rule");
});

test.each([
  [
    "names the default model as the editor does",
    { default_model_configuration_id: null },
    {},
    new RegExp(`^${messages.common.modelSelectors.globalDefault.label}`),
  ],
  [
    "says when the agent's model did not load",
    { default_model_configuration_id: 3 },
    { "/api/llm/persona/7/providers": new Response("down", { status: 500 }) },
    copy.settings.modelLoadFailed,
  ],
  [
    "names the agent's labels while the label list fails",
    { labels: [{ id: 1, name: "Finance" }] },
    {
      "/api/llm/persona/7/providers": { providers: [] },
      "/api/persona/labels": new Response("down", { status: 500 }),
    },
    "Finance",
  ],
])("the Settings tab %s", async (_, over, routes, text) => {
  open({
    over,
    routes: { "/api/persona/labels": [], ...routes },
    search: "tab=settings",
  });

  expect(await screen.findByText(text)).toBeVisible();
});

test("a deleted agent's page does not show the agent on the next visit", async () => {
  let deleted = false;
  const toastSuccess = jest.spyOn(toast, "success").mockReturnValue("toast-id");
  const view = open({
    routes: {
      "/api/persona/7": () =>
        deleted
          ? new Response(JSON.stringify({ detail: "gone" }), { status: 404 })
          : { ...agent, permissions: { edit: true, delete: true } },
      "DELETE /api/persona/7": () => {
        deleted = true;
        return null;
      },
    },
  });

  await userEvent.click(
    await screen.findByRole("button", { name: "Delete agent" })
  );
  await userEvent.click(
    await screen.findByRole("button", { name: "Delete Agent" })
  );
  await waitFor(() => expect(toastSuccess).toHaveBeenCalled());
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Delete Agent" })).toBeNull()
  );
  await act(async () => {});

  view.rerender(<div />);
  view.rerender(<CustomizeAgentPage agentId={7} />);

  expect(await screen.findByText(/is not available to you/)).toBeVisible();
  expect(screen.queryByText("Support agent")).not.toBeInTheDocument();
});

test("a running save locks the fields of every tab, and its end closes edit mode", async () => {
  window.history.replaceState(
    null,
    "",
    "/app/customize/agents/7?tab=instructions&edit=1"
  );
  const success = jest.spyOn(toast, "success");
  let finishSave: (value: unknown) => void = () => undefined;
  const { fetchMock } = openEditor(
    "tab=instructions&edit=1",
    {},
    () =>
      new Promise((resolve) => {
        finishSave = resolve;
      })
  );

  await userEvent.type(
    field(await shownTab(), "textarea[name='instructions']"),
    " more"
  );
  const fields = screen.getAllByTestId("agent-edit-fields");
  expect(fields).toHaveLength(5);
  fields.forEach((panel) => expect(panel).not.toHaveAttribute("inert"));
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));
  await waitFor(() => expect(saveCalls(fetchMock)).toHaveLength(1));

  // Every tab's fields, with their switches, pickers and integrations.
  fields.forEach((panel) => expect(panel).toHaveAttribute("inert"));
  expect(screen.getByRole("button", { name: editCopy.cancel })).toBeDisabled();

  finishSave({ id: 7 });
  await waitFor(() => expect(success).toHaveBeenCalledWith(editCopy.saved));
  expect(mockReplace).toHaveBeenCalledWith(
    "/app/customize/agents/7?tab=instructions",
    expect.anything()
  );
});

test("a failed save keeps edit mode and the draft of every tab, unlocks the fields and gives focus back to Save", async () => {
  const failure = jest.spyOn(toast, "error");
  let failSave: (value: unknown) => void = () => undefined;
  const { fetchMock } = openEditor(
    "tab=overview&edit=1",
    {},
    () =>
      new Promise((resolve) => {
        failSave = resolve;
      })
  );

  const starter = field<HTMLInputElement>(
    await shownTab(),
    "input[name='starter_messages.0']"
  );
  await userEvent.type(starter, "Hi");
  await userEvent.click(screen.getByRole("tab", { name: /^Instructions/ }));
  const textarea = field<HTMLTextAreaElement>(
    await shownTab(/instructions$/),
    "textarea[name='instructions']"
  );
  await userEvent.type(textarea, " more");
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));
  await waitFor(() => expect(saveCalls(fetchMock)).toHaveLength(1));
  // The user clicks elsewhere on the page while the save runs.
  (document.activeElement as HTMLElement | null)?.blur();
  failSave(new Response('{"detail":"down"}', { status: 500 }));

  await waitFor(() => expect(failure).toHaveBeenCalled());
  screen
    .getAllByTestId("agent-edit-fields")
    .forEach((panel) => expect(panel).not.toHaveAttribute("inert"));
  expect(screen.getByRole("button", { name: editCopy.save })).toHaveFocus();
  expect(textarea).toHaveValue("Old instructions more");
  expect(starter).toHaveValue("Hi");
});
test("the save of a reopened edit session sends only what changed in it", async () => {
  window.history.replaceState(
    null,
    "",
    "/app/customize/agents/7?tab=instructions&edit=1"
  );
  let stored: Record<string, unknown> = { ...agent, ...EDITOR };
  const view = open({
    search: "tab=instructions&edit=1",
    routes: {
      "/api/persona/7": () => stored,
      "PATCH /api/persona/7/fields": (init?: RequestInit) => {
        stored = { ...stored, ...JSON.parse(String(init?.body)) };
        return { id: 7 };
      },
    },
  });
  const { fetchMock } = view;

  await userEvent.type(
    field(await shownTab(), "textarea[name='instructions']"),
    " more"
  );
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));
  await waitFor(() =>
    expect(mockReplace).toHaveBeenCalledWith(
      "/app/customize/agents/7?tab=instructions",
      expect.anything()
    )
  );
  // Edit mode closes, then the user opens it again on the reloaded agent.
  mockSearch = "tab=instructions";
  view.rerender(<CustomizeAgentPage agentId={7} />);
  await screen.findByRole("button", { name: "Edit agent" });
  mockSearch = "tab=instructions&edit=1";
  view.rerender(<CustomizeAgentPage agentId={7} />);
  await waitFor(() =>
    expect(
      field<HTMLTextAreaElement>(
        document.querySelector<HTMLElement>(
          '[role="tabpanel"][data-state="active"]'
        )!,
        "textarea[name='instructions']"
      )
    ).toHaveValue("Old instructions more")
  );
  await userEvent.type(
    field(await shownTab(), "textarea[name='instructions']"),
    " again"
  );
  await userEvent.click(screen.getByRole("button", { name: editCopy.save }));

  await waitFor(() => expect(saveCalls(fetchMock)).toHaveLength(2));
  const [, second] = saveCalls(fetchMock);
  expect(JSON.parse(String(second?.[1]?.body))).toEqual({
    system_prompt: "Old instructions more again",
  });
});
