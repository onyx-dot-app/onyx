import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { act } from "@testing-library/react";
import { useSWRConfig } from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import IntegrationActionsTab from "@/sections/integrations/IntegrationActionsTab";
import messages from "@/i18n/messages/en.json";
import {
  makeAction,
  makeDetail,
  mockFetch,
  requestBody,
} from "@tests/setup/integrationTestUtils";

const copy = messages.admin.integrations.detail.actions;
const labels = messages.actions.policyToggle;
const URL_ACTIONS = "/api/admin/integrations/1/actions";

const actions = [
  makeAction(),
  makeAction({
    id: 2,
    key: "get_issue",
    display_name: "Get issue",
    description: "Read one issue",
  }),
  makeAction({
    id: 3,
    key: "create_issue",
    display_name: "Create issue",
    description: "Create an issue",
    read_only: false,
    default_policy: "ask",
    admin_policy: "blocked",
    effective_admin_policy: "blocked",
  }),
];

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

function rowOf(name: string): HTMLElement {
  const toggle = screen.getByRole("group", { name });
  const row = toggle.closest("tr");
  if (!(row instanceof HTMLElement)) throw new Error(`No row for ${name}`);
  return row;
}

/** The action settings that the PUT mock saves and returns. */
function savingActions(source: typeof actions) {
  return (init?: RequestInit) => {
    const body = JSON.parse(String(init?.body));
    return {
      default_policy: body.default_policy ?? null,
      actions: source.map((action) =>
        action.id in body.actions
          ? {
              ...action,
              admin_policy: body.actions[action.id],
              effective_admin_policy: body.actions[action.id] ?? "allow",
            }
          : action
      ),
    };
  };
}

/** The parsed bodies of the PUTs of the action settings, in order. */
function savedBodies(fetchMock: jest.SpyInstance): unknown[] {
  return fetchMock.mock.calls
    .filter(
      ([input, init]) => String(input) === URL_ACTIONS && init?.method === "PUT"
    )
    .map(([, init]) => JSON.parse(String(init?.body)));
}

/** Twelve actions, more than one page of ten. */
const many = Array.from({ length: 12 }, (_, index) =>
  makeAction({
    id: index + 1,
    key: `action_${index + 1}`,
    display_name: `Action ${index + 1}`,
    description: `Does thing ${index + 1}`,
  })
);

afterEach(() => jest.restoreAllMocks());

let revalidateActions: () => Promise<unknown> = async () => undefined;

/** Lets a test revalidate the actions, as a window focus does in the app. */
function ActionsRevalidator() {
  const { mutate } = useSWRConfig();
  revalidateActions = () => mutate(SWR_KEYS.adminIntegrationActions(1));
  return null;
}

test("lists the actions in one table with no group heading, marks read-only and write actions, and hides a description that repeats the name", async () => {
  mockFetch({
    [URL_ACTIONS]: {
      default_policy: null,
      actions: [
        ...actions,
        makeAction({
          id: 4,
          key: "read_wiki",
          display_name: "Read wiki",
          description: "Read wiki.",
          read_only: null,
          default_policy: "ask",
        }),
        makeAction({
          id: 5,
          key: "list_orders",
          display_name: "List orders.",
          description: "List orders.",
          read_only: true,
        }),
      ],
    },
  });
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  expect(await screen.findByText("Read wiki")).toBeInTheDocument();
  for (const heading of ["Other Actions", "Write Actions", "Read-Only Actions"])
    expect(screen.queryByText(heading)).not.toBeInTheDocument();
  expect(
    within(rowOf("Create issue")).getByText(copy.badge.write)
  ).toBeVisible();
  expect(
    within(rowOf("Get issue")).getByText(copy.badge.readOnly)
  ).toBeVisible();
  expect(
    within(rowOf("Read wiki")).queryByText(copy.badge.readOnly)
  ).not.toBeInTheDocument();
  expect(screen.queryByText("Read wiki.")).not.toBeInTheDocument();
  expect(screen.getAllByText("List orders.")).toHaveLength(1);
});

test("the search finds an action by the words of a description that is hidden because it repeats the name", async () => {
  mockFetch({
    [URL_ACTIONS]: {
      default_policy: null,
      actions: [
        ...actions,
        makeAction({
          id: 4,
          key: "reset_cache",
          display_name: "reset_cache",
          description: "Reset cache",
        }),
      ],
    },
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  await waitFor(() => rowOf("reset_cache"));
  expect(screen.queryByText("Reset cache")).not.toBeInTheDocument();

  await u.type(screen.getByLabelText("Search 4 actions"), "reset cache");
  expect(rowOf("reset_cache")).toBeVisible();
  expect(
    screen.queryByRole("group", { name: "Get issue" })
  ).not.toBeInTheDocument();
});

test("a long action name and description stay on one line each in a table of the window's width", async () => {
  jest.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(768);
  const name = `Batch update ${"spreadsheet ".repeat(20)}`.trim();
  const description = "Applies one or more updates to the spreadsheet. ".repeat(
    30
  );
  mockFetch({
    [URL_ACTIONS]: {
      default_policy: null,
      actions: [makeAction({ display_name: name, description })],
    },
  });
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  const table = await screen.findByRole("table", { name: copy.title });
  expect(table).toHaveStyle({ width: "768px" });
  for (const text of [name, description.trim()]) {
    const clamped = within(table).getByText(text);
    expect(clamped).toHaveClass("truncate");
    // Neither the cell nor the content around the text takes the width of
    // the text, so the clamp cuts it.
    expect(clamped.closest(".tbl-cell-inner")).toHaveClass("w-0", "min-w-full");
    expect(clamped.closest(".flex-1")).toHaveClass("w-0", "min-w-0");
  }
});

test("the action column resizes against the permission column", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions } });
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  const table = await screen.findByRole("table", { name: copy.title });
  expect(
    within(table)
      .getByRole("columnheader", { name: copy.columns.action })
      .querySelector(".cursor-col-resize")
  ).toBeInTheDocument();
});

test("an app lists its tools in one list, with no product name", async () => {
  mockFetch({
    [URL_ACTIONS]: {
      default_policy: null,
      actions: [
        makeAction({
          id: 1,
          key: "search",
          display_name: "search",
          mcp_server_id: 11,
        }),
        makeAction({
          id: 2,
          key: "send",
          display_name: "send",
          read_only: false,
          mcp_server_id: 11,
        }),
        makeAction({
          id: 3,
          key: "list",
          display_name: "list",
          mcp_server_id: 12,
        }),
      ],
    },
  });
  const product = (key: string, name: string, mcpServerId: number | null) => ({
    key,
    name,
    url: `https://${key}.example.com/mcp`,
    enabled: mcpServerId !== null,
    mcp_server_id: mcpServerId,
    allowed: true,
    reason: null,
  });
  render(
    <IntegrationActionsTab
      integration={makeDetail({
        config: {
          shape: "mcp_server",
          server_url: "https://gmail.example.com/mcp",
          transport: "STREAMABLE_HTTP",
          sends_chat_file_ids: false,
          catalog_key: "google_workspace",
          products: [
            product("gmail", "Gmail", 11),
            product("drive", "Drive", 12),
            product("calendar", "Calendar", null),
          ],
          uses_onyx_client: false,
        },
      })}
      onOpenConfiguration={jest.fn()}
    />
  );
  expect(await screen.findByText("search")).toBeInTheDocument();
  expect(
    screen.getAllByRole("group", { name: /^(search|send|list)$/ })
  ).toHaveLength(3);
  for (const product of ["Gmail", "Drive", "Calendar"])
    expect(screen.queryByText(product)).not.toBeInTheDocument();
});

test("an action name that two products share shows its product", async () => {
  mockFetch({
    [URL_ACTIONS]: {
      default_policy: null,
      actions: [
        makeAction({
          id: 1,
          key: "search",
          display_name: "Search",
          mcp_server_id: 11,
        }),
        makeAction({
          id: 2,
          key: "search",
          display_name: "Search",
          mcp_server_id: 12,
        }),
        makeAction({
          id: 3,
          key: "list",
          display_name: "List",
          mcp_server_id: 12,
        }),
      ],
    },
  });
  render(
    <IntegrationActionsTab
      integration={makeDetail({
        config: {
          shape: "mcp_server",
          server_url: "https://gmail.example.com/mcp",
          transport: "STREAMABLE_HTTP",
          sends_chat_file_ids: false,
          catalog_key: "google_workspace",
          products: [
            {
              key: "gmail",
              name: "Gmail",
              url: "https://gmail.example.com/mcp",
              enabled: true,
              mcp_server_id: 11,
              allowed: true,
              reason: null,
            },
            {
              key: "drive",
              name: "Drive",
              url: "https://drive.example.com/mcp",
              enabled: true,
              mcp_server_id: 12,
              allowed: true,
              reason: null,
            },
          ],
          uses_onyx_client: false,
        },
      })}
      onOpenConfiguration={jest.fn()}
    />
  );
  expect(await screen.findByText("Search (Gmail)")).toBeInTheDocument();
  expect(screen.getByText("Search (Drive)")).toBeInTheDocument();
  expect(screen.getByText("List")).toBeInTheDocument();
});

test("the action search matches the product in a shown name", async () => {
  mockFetch({
    [URL_ACTIONS]: {
      default_policy: null,
      actions: [
        makeAction({
          id: 1,
          key: "search",
          display_name: "Search",
          description: null,
          mcp_server_id: 11,
        }),
        makeAction({
          id: 2,
          key: "search",
          display_name: "Search",
          description: null,
          mcp_server_id: 12,
        }),
      ],
    },
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail({
        config: {
          shape: "mcp_server",
          server_url: "https://gmail.example.com/mcp",
          transport: "STREAMABLE_HTTP",
          sends_chat_file_ids: false,
          catalog_key: "google_workspace",
          products: [
            {
              key: "gmail",
              name: "Gmail",
              url: "https://gmail.example.com/mcp",
              enabled: true,
              mcp_server_id: 11,
              allowed: true,
              reason: null,
            },
            {
              key: "drive",
              name: "Drive",
              url: "https://drive.example.com/mcp",
              enabled: true,
              mcp_server_id: 12,
              allowed: true,
              reason: null,
            },
          ],
          uses_onyx_client: false,
        },
      })}
      onOpenConfiguration={jest.fn()}
    />
  );
  await screen.findByText("Search (Gmail)");
  await u.type(screen.getByLabelText("Search 2 actions"), "gmail");
  expect(screen.getByText("Search (Gmail)")).toBeInTheDocument();
  expect(screen.queryByText("Search (Drive)")).not.toBeInTheDocument();
});

test("shows the settings card, and each row shows only its effective value", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions } });
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  const settings = await screen.findByRole("region", { name: copy.settings });
  expect(within(settings).getByText(copy.default.title)).toBeInTheDocument();
  expect(within(settings).getByText(copy.default.unset)).toBeInTheDocument();
  expect(
    within(settings).getByRole("switch", { name: copy.alwaysAllow.title })
  ).toBeInTheDocument();
  // The two settings rows have the card's gap between them, with no line.
  expect(settings.querySelector(".opal-divider")).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Auto-approve" })
  ).not.toBeInTheDocument();
  expect(screen.queryByText("Uses default")).not.toBeInTheDocument();
  expect(screen.queryByText("Set by admin")).not.toBeInTheDocument();

  expect(
    within(rowOf("List issues")).getByRole("button", {
      name: labels.always.label,
    })
  ).toHaveAttribute("aria-pressed", "true");
  expect(
    within(rowOf("Create issue")).getByRole("button", {
      name: labels.deny.label,
    })
  ).toHaveAttribute("aria-pressed", "true");
});

test("each change saves at once and quietly with only the value that changed, and the tab has no Save", async () => {
  const toastSuccess = jest.spyOn(toast, "success");
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions },
    [`PUT ${URL_ACTIONS}`]: (init?: RequestInit) => {
      const body = JSON.parse(String(init?.body));
      return {
        default_policy: body.default_policy ?? null,
        actions: actions.map((action) =>
          action.id in body.actions
            ? {
                ...action,
                admin_policy: body.actions[action.id],
                effective_admin_policy: body.actions[action.id],
              }
            : action
        ),
      };
    },
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  await screen.findByText(copy.default.title);
  expect(
    screen.queryByRole("button", { name: "Save" })
  ).not.toBeInTheDocument();

  const defaultRow = screen.getByRole("group", { name: copy.default.title });
  await u.click(
    within(defaultRow).getByRole("button", { name: labels.ask.label })
  );
  await waitFor(() =>
    expect(savedBodies(fetchMock)).toEqual([
      { default_policy: "ask", actions: {} },
    ])
  );
  expect(
    within(rowOf("List issues")).getByRole("button", {
      name: labels.ask.label,
    })
  ).toHaveAttribute("aria-pressed", "true");

  await u.click(
    within(rowOf("Get issue")).getByRole("button", { name: labels.ask.label })
  );
  await waitFor(() =>
    expect(savedBodies(fetchMock)).toEqual([
      { default_policy: "ask", actions: {} },
      { actions: { 2: "ask" } },
    ])
  );
  await waitFor(() =>
    expect(
      within(rowOf("Get issue")).getByRole("button", { name: labels.ask.label })
    ).toBeEnabled()
  );

  // A click on the value that is already saved sends nothing.
  await u.click(
    within(rowOf("Get issue")).getByRole("button", { name: labels.ask.label })
  );
  expect(savedBodies(fetchMock)).toHaveLength(2);
  expect(toastSuccess).not.toHaveBeenCalled();
});

test("a change after a revalidation saves only its own row", async () => {
  // Another admin blocked Get issue and allowed Create issue.
  const newerPolicy = { 2: "blocked", 3: "allow" } as const;
  const newer = actions.map((action) =>
    action.id === 2 || action.id === 3
      ? {
          ...action,
          admin_policy: newerPolicy[action.id],
          effective_admin_policy: newerPolicy[action.id],
        }
      : action
  );
  let loads = 0;
  const fetchMock = mockFetch({
    [URL_ACTIONS]: () => {
      loads += 1;
      return { default_policy: null, actions: loads === 1 ? actions : newer };
    },
    [`PUT ${URL_ACTIONS}`]: { default_policy: "ask", actions: newer },
  });
  const u = user();
  render(
    <>
      <IntegrationActionsTab
        integration={makeDetail()}
        onOpenConfiguration={jest.fn()}
      />
      <ActionsRevalidator />
    </>
  );
  await screen.findByText(copy.default.title);
  await act(async () => {
    await revalidateActions();
  });
  await waitFor(() =>
    expect(
      within(rowOf("Create issue")).getByRole("button", {
        name: labels.always.label,
      })
    ).toHaveAttribute("aria-pressed", "true")
  );

  const defaultRow = screen.getByRole("group", { name: copy.default.title });
  await u.click(
    within(defaultRow).getByRole("button", { name: labels.ask.label })
  );
  await waitFor(() =>
    expect(savedBodies(fetchMock)).toEqual([
      { default_policy: "ask", actions: {} },
    ])
  );
  expect(
    within(rowOf("Get issue")).getByRole("button", { name: labels.deny.label })
  ).toHaveAttribute("aria-pressed", "true");
});

test("a reload that answers after a change keeps the changed setting", async () => {
  let answerReload: () => void = () => undefined;
  mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions },
    [`PUT ${URL_ACTIONS}`]: savingActions(actions),
    // The reload lists the settings from before the change.
    [`POST ${URL_ACTIONS}/refresh`]: () =>
      new Promise((resolve) => {
        answerReload = () => resolve({ default_policy: null, actions });
      }),
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail({ auth_mode: "none", auth_method: null })}
      onOpenConfiguration={jest.fn()}
    />
  );
  const refresh = await screen.findByRole("button", { name: copy.refresh });
  const listIssues = () => within(rowOf("List issues"));
  await u.click(refresh);
  await u.click(listIssues().getByRole("button", { name: labels.deny.label }));
  await act(async () => answerReload());

  await waitFor(() => expect(refresh).toBeEnabled());
  await waitFor(() =>
    expect(
      listIssues().getByRole("button", { name: labels.deny.label })
    ).toHaveAttribute("aria-pressed", "true")
  );
});

test("a row save locks only that row, and a failed save puts back only its row", async () => {
  const toastError = jest.spyOn(toast, "error");
  let failSave: (response: Response) => void = () => undefined;
  mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions },
    [`PUT ${URL_ACTIONS}`]: () =>
      new Promise<Response>((resolve) => {
        failSave = resolve;
      }),
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail({ auth_mode: "none", auth_method: null })}
      onOpenConfiguration={jest.fn()}
    />
  );
  const refresh = await screen.findByRole("button", { name: copy.refresh });
  const listIssues = () => within(rowOf("List issues"));
  await u.click(listIssues().getByRole("button", { name: labels.deny.label }));

  expect(
    listIssues().getByRole("button", { name: labels.deny.label })
  ).toHaveAttribute("aria-pressed", "true");
  expect(
    listIssues().getByRole("button", { name: labels.ask.label })
  ).toBeDisabled();
  expect(refresh).toBeEnabled();
  expect(screen.getByLabelText("Search 3 actions")).toBeEnabled();
  expect(
    within(rowOf("Get issue")).getByRole("button", { name: labels.ask.label })
  ).toBeEnabled();

  await act(async () => {
    failSave(
      new Response(JSON.stringify({ detail: "Not saved." }), { status: 500 })
    );
  });
  await waitFor(() => expect(toastError).toHaveBeenCalledWith("Not saved."));
  expect(toastError).toHaveBeenCalledTimes(1);
  expect(
    listIssues().getByRole("button", { name: labels.always.label })
  ).toHaveAttribute("aria-pressed", "true");
  expect(
    within(rowOf("Create issue")).getByRole("button", {
      name: labels.deny.label,
    })
  ).toHaveAttribute("aria-pressed", "true");
});

test("fast changes to several rows save in order and keep the final values", async () => {
  const answers: ((body: unknown) => void)[] = [];
  // The server keeps each save, so a later answer holds the earlier one.
  let stored = actions;
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions },
    [`PUT ${URL_ACTIONS}`]: (init?: RequestInit) =>
      new Promise((resolve) => {
        answers.push(() => {
          const saved = savingActions(stored)(init);
          stored = saved.actions;
          resolve(saved);
        });
      }),
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  await waitFor(() => rowOf("List issues"));
  await u.click(
    within(rowOf("List issues")).getByRole("button", { name: labels.ask.label })
  );
  await u.click(
    within(rowOf("Get issue")).getByRole("button", { name: labels.deny.label })
  );
  // The second save waits for the first.
  await waitFor(() => expect(savedBodies(fetchMock)).toHaveLength(1));
  await act(async () => answers[0]?.(null));
  await waitFor(() => expect(savedBodies(fetchMock)).toHaveLength(2));
  await act(async () => answers[1]?.(null));

  expect(savedBodies(fetchMock)).toEqual([
    { actions: { 1: "ask" } },
    { actions: { 2: "blocked" } },
  ]);
  await waitFor(() =>
    expect(
      within(rowOf("Get issue")).getByRole("button", {
        name: labels.deny.label,
      })
    ).toBeEnabled()
  );
  expect(
    within(rowOf("Get issue")).getByRole("button", { name: labels.deny.label })
  ).toHaveAttribute("aria-pressed", "true");
  expect(
    within(rowOf("List issues")).getByRole("button", {
      name: labels.ask.label,
    })
  ).toHaveAttribute("aria-pressed", "true");
});

test("shows ten actions a page, and the search looks through every page from page 1", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions: many } });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  await waitFor(() => rowOf("Action 1"));
  expect(screen.getAllByRole("group", { name: /^Action \d+$/ })).toHaveLength(
    10
  );
  expect(screen.queryByText("Action 12")).not.toBeInTheDocument();
  await u.click(screen.getByRole("button", { name: "Next page" }));
  expect(screen.getByText("Action 12")).toBeInTheDocument();
  expect(screen.queryByText("Action 1")).not.toBeInTheDocument();

  await u.click(screen.getByRole("button", { name: "Previous page" }));
  await u.type(screen.getByLabelText("Search 12 actions"), "thing 11");
  expect(screen.getByText("Action 11")).toBeInTheDocument();
  expect(screen.getAllByRole("group", { name: /^Action \d+$/ })).toHaveLength(
    1
  );
});

test("selected rows show the bulk bar, and Set Permission saves only them, quietly", async () => {
  const toastSuccess = jest.spyOn(toast, "success");
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions },
    [`PUT ${URL_ACTIONS}`]: savingActions(actions),
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  await waitFor(() => rowOf("List issues"));
  expect(
    screen.queryByRole("combobox", { name: /Set the permission/ })
  ).not.toBeInTheDocument();
  await u.click(screen.getByRole("checkbox", { name: "Select List issues" }));
  await u.click(screen.getByRole("checkbox", { name: "Select Get issue" }));
  expect(screen.getByText("2 selected")).toBeInTheDocument();

  await u.click(
    screen.getByRole("combobox", {
      name: "Set the permission of 2 selected actions",
    })
  );
  await u.click(await screen.findByRole("option", { name: labels.deny.label }));
  await waitFor(() =>
    expect(savedBodies(fetchMock)).toEqual([
      { actions: { 1: "blocked", 2: "blocked" } },
    ])
  );
  await waitFor(() =>
    expect(
      within(rowOf("Get issue")).getByRole("button", {
        name: labels.deny.label,
      })
    ).toBeEnabled()
  );
  expect(toastSuccess).not.toHaveBeenCalled();

  await u.click(screen.getByRole("button", { name: copy.bulk.clear }));
  expect(screen.queryByText("2 selected")).not.toBeInTheDocument();
});

test("the header checkbox selects every action on every page, and the bulk set covers them all", async () => {
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions: many },
    [`PUT ${URL_ACTIONS}`]: savingActions(many),
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  await waitFor(() => rowOf("Action 1"));
  await u.click(screen.getByRole("checkbox", { name: "Select Action 1" }));
  expect(screen.getByText("1 selected")).toBeInTheDocument();
  await u.click(screen.getByRole("checkbox", { name: "Select all" }));
  await u.click(screen.getByRole("checkbox", { name: "Select all" }));
  expect(screen.getByText("12 selected")).toBeInTheDocument();

  await u.click(
    screen.getByRole("combobox", {
      name: "Set the permission of 12 selected actions",
    })
  );
  await u.click(await screen.findByRole("option", { name: labels.ask.label }));
  await waitFor(() =>
    expect(savedBodies(fetchMock)).toEqual([
      {
        actions: Object.fromEntries(many.map((action) => [action.id, "ask"])),
      },
    ])
  );
});

test("the type filter lists its actions from page 1, counts them in the search, and the bulk set covers only them", async () => {
  // Read-only: 1 to 8. No hint: 9. Write: 10 to 12.
  const mixed = many.map((action) => ({
    ...action,
    read_only: action.id > 9 ? false : action.id === 9 ? null : true,
  }));
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions: mixed },
    [`PUT ${URL_ACTIONS}`]: savingActions(mixed),
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  await waitFor(() => rowOf("Action 1"));
  await u.click(screen.getByRole("button", { name: "Next page" }));
  expect(screen.getByText("Action 12")).toBeInTheDocument();

  await u.click(screen.getByRole("combobox", { name: copy.filter.label }));
  expect(
    screen.getAllByRole("option").map((option) => option.textContent)
  ).toEqual([
    copy.filter.all,
    copy.badge.readOnly,
    copy.badge.write,
    copy.filter.unknown,
  ]);
  await u.click(screen.getByRole("option", { name: copy.badge.write }));
  expect(
    screen
      .getAllByRole("group", { name: /^Action \d+$/ })
      .map((group) => group.getAttribute("aria-label"))
  ).toEqual(["Action 10", "Action 11", "Action 12"]);
  expect(screen.getByLabelText("Search 3 actions")).toBeInTheDocument();

  await u.click(screen.getByRole("checkbox", { name: "Select all" }));
  expect(screen.getByText("3 selected")).toBeInTheDocument();
  await u.click(
    screen.getByRole("combobox", {
      name: "Set the permission of 3 selected actions",
    })
  );
  await u.click(await screen.findByRole("option", { name: labels.ask.label }));
  await waitFor(() =>
    expect(savedBodies(fetchMock)).toEqual([
      { actions: { 10: "ask", 11: "ask", 12: "ask" } },
    ])
  );

  await u.type(screen.getByLabelText("Search 3 actions"), "thing 11");
  expect(screen.getAllByRole("group", { name: /^Action \d+$/ })).toHaveLength(
    1
  );
  await u.clear(screen.getByLabelText("Search 3 actions"));

  await u.click(screen.getByRole("combobox", { name: copy.filter.label }));
  await u.click(screen.getByRole("option", { name: copy.filter.unknown }));
  expect(screen.queryByText("3 selected")).not.toBeInTheDocument();
  expect(
    screen
      .getAllByRole("group", { name: /^Action \d+$/ })
      .map((group) => group.getAttribute("aria-label"))
  ).toEqual(["Action 9"]);
});

test("hides an unavailable action and leaves its setting out of a save", async () => {
  const fetchMock = mockFetch({
    [URL_ACTIONS]: {
      default_policy: null,
      actions: actions.map((action) =>
        action.id === 3 ? { ...action, available: false } : action
      ),
    },
    [`PUT ${URL_ACTIONS}`]: { default_policy: null, actions },
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  const getIssue = within(await waitFor(() => rowOf("Get issue")));
  expect(screen.queryByText("Create issue")).not.toBeInTheDocument();
  await u.click(getIssue.getByRole("button", { name: labels.ask.label }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_ACTIONS)).toEqual({
      actions: { 2: "ask" },
    })
  );
});

test("Use defaults clears the admin values of the selected actions", async () => {
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: "allow", actions },
    [`PUT ${URL_ACTIONS}`]: {
      default_policy: "allow",
      actions: actions.map((action) =>
        action.id === 3
          ? { ...action, admin_policy: null, effective_admin_policy: "ask" }
          : action
      ),
    },
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  await waitFor(() => rowOf("Create issue"));
  await u.click(screen.getByRole("checkbox", { name: "Select Create issue" }));
  await u.click(
    screen.getByRole("combobox", {
      name: "Set the permission of 1 selected action",
    })
  );
  await u.click(await screen.findByRole("option", { name: copy.useDefaults }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_ACTIONS)).toEqual({
      actions: { 3: null },
    })
  );
  // The row follows the default again.
  await waitFor(() =>
    expect(
      within(rowOf("Create issue")).getByRole("button", {
        name: labels.always.label,
      })
    ).toHaveAttribute("aria-pressed", "true")
  );
});

test("reloads the actions of an MCP server from the icon button, and says how many it found", async () => {
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions: [] },
    [`POST ${URL_ACTIONS}/refresh`]: { default_policy: null, actions },
  });
  const toastSuccess = jest.spyOn(toast, "success");
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail({ auth_mode: "none", auth_method: null })}
      onOpenConfiguration={jest.fn()}
    />
  );
  expect(await screen.findByText(copy.empty)).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  const refresh = screen.getByRole("button", { name: copy.refresh });
  expect(refresh).not.toHaveTextContent(/\S/);
  await u.click(refresh);
  const search = await screen.findByLabelText("Search 3 actions");
  expect(toastSuccess).toHaveBeenCalledWith("Found 3 actions.");
  // The reload sits in the list's own bar: after the search, above the
  // table.
  const reload = screen.getByRole("button", { name: copy.refresh });
  expect(
    search.compareDocumentPosition(reload) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(
    reload.compareDocumentPosition(screen.getByRole("table")) &
      Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(
    fetchMock.mock.calls.some(
      ([input, init]) =>
        String(input) === `${URL_ACTIONS}/refresh` && init?.method === "POST"
    )
  ).toBe(true);
});

test("asks to connect an MCP server before its actions load", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions: [] } });
  const onOpenConfiguration = jest.fn();
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail({
        auth_mode: "shared",
        organization_status: {
          state: "not_set_up",
          reason: null,
          uses_organization_connection: false,
        },
      })}
      onOpenConfiguration={onOpenConfiguration}
    />
  );
  expect(await screen.findByText(copy.connectFirst.title)).toBeInTheDocument();
  await u.click(screen.getByRole("button", { name: copy.connectFirst.open }));
  expect(onOpenConfiguration).toHaveBeenCalledWith("signIn");
});

test("has no Refresh button for an app and no edits without manage access", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions } });
  render(
    <IntegrationActionsTab
      integration={makeDetail({
        shape: "openapi",
        kind: "api",
        can_manage: false,
      })}
      onOpenConfiguration={jest.fn()}
    />
  );
  await waitFor(() => rowOf("Create issue"));
  expect(
    screen.queryByRole("button", { name: copy.refresh })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("checkbox", { name: "Select Create issue" })
  ).not.toBeInTheDocument();
  expect(
    within(rowOf("Create issue")).getByRole("button", {
      name: labels.ask.label,
    })
  ).toBeDisabled();
  expect(
    within(rowOf("Create issue")).getByRole("button", {
      name: labels.deny.label,
    })
  ).toHaveAttribute("aria-pressed", "true");
});

test("offers Connect my account for an individual MCP server, in place of Refresh", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions: [] } });
  const connect = jest.fn();
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail({ auth_mode: "individual" })}
      onOpenConfiguration={jest.fn()}
      myAccount={{ busy: false, connect }}
    />
  );
  expect(
    await screen.findByText(copy.connectFirst.individualTitle)
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.connectFirst.open })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.refresh })
  ).not.toBeInTheDocument();
  await u.click(
    screen.getByRole("button", {
      name: messages.admin.integrations.detail.myAccount.connect,
    })
  );
  expect(connect).toHaveBeenCalled();
});

test("each choice explains itself, and a phone shows the choices as icons", async () => {
  const width = window.innerWidth;
  window.innerWidth = 390;
  try {
    mockFetch({ [URL_ACTIONS]: { default_policy: null, actions } });
    const u = user();
    render(
      <IntegrationActionsTab
        integration={makeDetail()}
        onOpenConfiguration={jest.fn()}
      />
    );
    const ask = await waitFor(() =>
      within(rowOf("List issues")).getByRole("button", {
        name: labels.ask.label,
      })
    );
    // The name is in the tooltip only, so the action name keeps the row.
    await waitFor(() => expect(ask).not.toHaveTextContent(labels.ask.label));
    await u.hover(ask);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      labels.ask.description
    );
  } finally {
    window.innerWidth = width;
  }
});

test("locks Allow for an action that always asks, with the reason", async () => {
  const fetchMock = mockFetch({
    [URL_ACTIONS]: {
      default_policy: "allow",
      actions: [
        makeAction({ read_only: false }),
        makeAction({
          id: 5,
          key: "unspecified",
          display_name: "Other requests",
          description: "Requests that match no other action",
          read_only: false,
          default_policy: "ask",
          effective_admin_policy: "ask",
          always_asks: true,
        }),
      ],
    },
    [`PUT ${URL_ACTIONS}`]: { default_policy: "allow", actions: [] },
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail({ kind: "api", shape: "openapi" })}
      onOpenConfiguration={jest.fn()}
    />
  );
  const other = within(await waitFor(() => rowOf("Other requests")));
  expect(other.getByText(copy.alwaysAsks)).toBeInTheDocument();
  expect(
    other.getByRole("button", { name: labels.always.label })
  ).toBeDisabled();
  expect(other.getByRole("button", { name: labels.ask.label })).toHaveAttribute(
    "aria-pressed",
    "true"
  );
  expect(other.getByRole("button", { name: labels.deny.label })).toBeEnabled();

  await u.click(screen.getByRole("checkbox", { name: "Select all" }));
  await u.click(
    screen.getByRole("combobox", {
      name: "Set the permission of 2 selected actions",
    })
  );
  await u.click(
    await screen.findByRole("option", { name: labels.always.label })
  );
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_ACTIONS)).toEqual({
      actions: { 1: "allow" },
    })
  );
});

test("shows Ask for a stored Allow on an action that always asks", async () => {
  mockFetch({
    [URL_ACTIONS]: {
      default_policy: "allow",
      actions: [
        makeAction({
          id: 5,
          key: "unspecified",
          display_name: "Other requests",
          read_only: false,
          default_policy: "ask",
          admin_policy: "allow",
          effective_admin_policy: "ask",
          always_asks: true,
        }),
      ],
    },
  });
  render(
    <IntegrationActionsTab
      integration={makeDetail({ kind: "api", shape: "openapi" })}
      onOpenConfiguration={jest.fn()}
    />
  );
  const other = within(await waitFor(() => rowOf("Other requests")));
  expect(other.getByRole("button", { name: labels.ask.label })).toHaveAttribute(
    "aria-pressed",
    "true"
  );
});

test("a connected account with no actions keeps Refresh", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions: [] } });
  render(
    <IntegrationActionsTab
      integration={makeDetail({
        auth_mode: "individual",
        organization_status: null,
      })}
      onOpenConfiguration={jest.fn()}
    />
  );
  expect(
    await screen.findByRole("button", { name: copy.refresh })
  ).toBeInTheDocument();
  expect(
    screen.queryByText(copy.connectFirst.individualTitle)
  ).not.toBeInTheDocument();
});

test("after the admin disconnects, the stored actions give way to Connect", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions } });
  render(
    <IntegrationActionsTab
      integration={makeDetail({ auth_mode: "individual" })}
      onOpenConfiguration={jest.fn()}
      myAccount={{ busy: false, connect: jest.fn() }}
    />
  );
  expect(
    await screen.findByText(copy.connectFirst.individualTitle)
  ).toBeInTheDocument();
  expect(screen.queryByText("Create issue")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.refresh })
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});

test("saves whether users can save Always allow quietly", async () => {
  const toastSuccess = jest.spyOn(toast, "success");
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions },
    "PATCH /api/admin/integrations/1": makeDetail({
      users_can_save_always_allow: false,
    }),
  });
  render(
    <IntegrationActionsTab
      integration={makeDetail({ users_can_save_always_allow: true })}
      onOpenConfiguration={jest.fn()}
    />
  );
  const alwaysAllow = await screen.findByRole("switch", {
    name: copy.alwaysAllow.title,
  });
  expect(alwaysAllow).toBeChecked();

  await user().click(alwaysAllow);

  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PATCH", "/api/admin/integrations/1")
    ).toEqual({ users_can_save_always_allow: false })
  );
  // The switch stops loading once the save and its refetch end, after a
  // success toast would have shown.
  await waitFor(() =>
    expect(alwaysAllow.closest("[aria-busy]")).not.toBeInTheDocument()
  );
  expect(toastSuccess).not.toHaveBeenCalled();
});

test("a failed Always allow save shows the error and keeps the saved value", async () => {
  const toastError = jest.spyOn(toast, "error");
  mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions },
    "PATCH /api/admin/integrations/1": () =>
      new Response(JSON.stringify({ detail: "Not saved." }), { status: 500 }),
  });
  render(
    <IntegrationActionsTab
      integration={makeDetail({ users_can_save_always_allow: true })}
      onOpenConfiguration={jest.fn()}
    />
  );
  const alwaysAllow = await screen.findByRole("switch", {
    name: copy.alwaysAllow.title,
  });

  await user().click(alwaysAllow);

  await waitFor(() => expect(toastError).toHaveBeenCalledWith("Not saved."));
  expect(alwaysAllow).toBeChecked();
});

test("a user who cannot manage the integration cannot change Always allow", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions } });
  render(
    <IntegrationActionsTab
      integration={makeDetail({ can_manage: false })}
      onOpenConfiguration={jest.fn()}
    />
  );

  expect(
    await screen.findByRole("switch", { name: copy.alwaysAllow.title })
  ).toHaveAttribute("aria-disabled", "true");
});
