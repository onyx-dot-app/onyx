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
  const row = toggle.closest("div.flex.items-center.justify-between");
  if (!(row instanceof HTMLElement)) throw new Error(`No row for ${name}`);
  return row;
}

afterEach(() => jest.restoreAllMocks());

let revalidateActions: () => Promise<unknown> = async () => undefined;

/** Lets a test revalidate the actions, as a window focus does in the app. */
function ActionsRevalidator() {
  const { mutate } = useSWRConfig();
  revalidateActions = () => mutate(SWR_KEYS.adminIntegrationActions(1));
  return null;
}

test("groups actions with an unknown read-only state apart from write actions and hides a description that repeats the name", async () => {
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
  expect(
    await screen.findByText(copy.other.replace("{count}", "1"))
  ).toBeInTheDocument();
  expect(screen.getByText("Write Actions")).toBeInTheDocument();
  expect(screen.getByText("Read-Only Actions")).toBeInTheDocument();
  expect(screen.getByText("Read wiki")).toBeInTheDocument();
  expect(screen.queryByText("Read wiki.")).not.toBeInTheDocument();
  expect(screen.getAllByText("List orders.")).toHaveLength(1);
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
  expect(await screen.findByText("Read-Only Actions")).toBeInTheDocument();
  expect(screen.getByText("Write Actions")).toBeInTheDocument();
  expect(screen.getByText("2 actions")).toBeInTheDocument();
  expect(screen.getByText("1 action")).toBeInTheDocument();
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
  await u.type(screen.getByLabelText(copy.search), "gmail");
  expect(screen.getByText("Search (Gmail)")).toBeInTheDocument();
  expect(screen.queryByText("Search (Drive)")).not.toBeInTheDocument();
});

test("shows the default row, then read-only and write actions with their counts", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions } });
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  expect(await screen.findByText(copy.default.title)).toBeInTheDocument();
  expect(screen.getByText(copy.default.unset)).toBeInTheDocument();
  expect(screen.getByText("Read-Only Actions")).toBeInTheDocument();
  expect(screen.getByText("Write Actions")).toBeInTheDocument();
  expect(screen.getByText("2 actions")).toBeInTheDocument();
  expect(screen.getByText("1 action")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Auto-approve" })
  ).not.toBeInTheDocument();

  const listIssues = within(rowOf("List issues"));
  expect(listIssues.getByText(copy.usesDefault)).toBeInTheDocument();
  expect(
    listIssues.getByRole("button", { name: labels.always.label })
  ).toHaveAttribute("aria-pressed", "true");

  const createIssue = within(rowOf("Create issue"));
  expect(createIssue.getByText(copy.setByAdmin)).toBeInTheDocument();
  expect(
    createIssue.getByRole("button", { name: labels.deny.label })
  ).toHaveAttribute("aria-pressed", "true");
});

test("saves only the default row and the actions that changed", async () => {
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions },
    [`PUT ${URL_ACTIONS}`]: { default_policy: "ask", actions },
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  await screen.findByText(copy.default.title);
  expect(screen.getByRole("button", { name: copy.save })).toBeDisabled();

  const defaultRow = screen.getByRole("group", { name: copy.default.title });
  await u.click(
    within(defaultRow).getByRole("button", { name: labels.ask.label })
  );
  await u.click(
    within(rowOf("Get issue")).getByRole("button", { name: labels.ask.label })
  );
  expect(
    within(rowOf("Get issue")).getByText(copy.setByAdmin)
  ).toBeInTheDocument();
  expect(
    within(rowOf("List issues")).getByRole("button", {
      name: labels.ask.label,
    })
  ).toHaveAttribute("aria-pressed", "true");

  await u.click(screen.getByRole("button", { name: copy.save }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_ACTIONS)).toEqual({
      default_policy: "ask",
      actions: { 2: "ask" },
    })
  );
});

test("a save after a revalidation keeps the newer values of rows it did not change", async () => {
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
  const createIssue = () => within(rowOf("Create issue"));
  await u.click(createIssue().getByRole("button", { name: labels.ask.label }));
  await u.click(createIssue().getByRole("button", { name: labels.deny.label }));
  expect(screen.getByRole("button", { name: copy.save })).toBeDisabled();
  const defaultRow = screen.getByRole("group", { name: copy.default.title });
  await u.click(
    within(defaultRow).getByRole("button", { name: labels.ask.label })
  );

  await act(async () => {
    await revalidateActions();
  });
  await waitFor(() =>
    expect(
      createIssue().getByRole("button", { name: labels.always.label })
    ).toHaveAttribute("aria-pressed", "true")
  );
  expect(
    within(rowOf("Get issue")).getByRole("button", { name: labels.deny.label })
  ).toHaveAttribute("aria-pressed", "true");

  await u.click(screen.getByRole("button", { name: copy.save }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_ACTIONS)).toEqual({
      default_policy: "ask",
      actions: {},
    })
  );
});

test("an edit that a revalidation saved does not cover a later value", async () => {
  const withCreateIssue = (policy: "ask" | "allow") =>
    actions.map((action) =>
      action.id === 3
        ? { ...action, admin_policy: policy, effective_admin_policy: policy }
        : action
    );
  let loads = 0;
  mockFetch({
    [URL_ACTIONS]: () => {
      loads += 1;
      const policy = loads === 2 ? "ask" : "allow";
      return {
        default_policy: null,
        actions: loads === 1 ? actions : withCreateIssue(policy),
      };
    },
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
  const createIssue = () => within(rowOf("Create issue"));
  await u.click(createIssue().getByRole("button", { name: labels.ask.label }));

  for (let round = 0; round < 2; round++) {
    await act(async () => {
      await revalidateActions();
    });
  }
  await waitFor(() =>
    expect(
      createIssue().getByRole("button", { name: labels.always.label })
    ).toHaveAttribute("aria-pressed", "true")
  );
  expect(screen.getByRole("button", { name: copy.save })).toBeDisabled();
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
  await u.click(screen.getByRole("button", { name: copy.save }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_ACTIONS)).toEqual({
      actions: { 2: "ask" },
    })
  );
});

test("Use defaults clears the admin values of a group", async () => {
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: "allow", actions },
    [`PUT ${URL_ACTIONS}`]: { default_policy: "allow", actions },
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail()}
      onOpenConfiguration={jest.fn()}
    />
  );
  await screen.findByText("Write Actions");
  const selects = screen.getAllByRole("combobox");
  await u.click(selects[selects.length - 1] as HTMLElement);
  await u.click(await screen.findByRole("option", { name: copy.useDefaults }));
  expect(
    within(rowOf("Create issue")).getByText(copy.usesDefault)
  ).toBeInTheDocument();
  await u.click(screen.getByRole("button", { name: copy.save }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_ACTIONS)).toEqual({
      actions: { 3: null },
    })
  );
});

test("refreshes the actions of an MCP server", async () => {
  const fetchMock = mockFetch({
    [URL_ACTIONS]: { default_policy: null, actions: [] },
    [`POST ${URL_ACTIONS}/refresh`]: { default_policy: null, actions },
  });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail({ auth_mode: "none", auth_method: null })}
      onOpenConfiguration={jest.fn()}
    />
  );
  expect(await screen.findByText(copy.empty)).toBeInTheDocument();
  expect(screen.queryByLabelText(copy.search)).not.toBeInTheDocument();
  await u.click(screen.getByRole("button", { name: copy.refresh }));
  expect(await screen.findByText("Read-Only Actions")).toBeInTheDocument();
  expect(screen.getByLabelText(copy.search)).toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(
      ([input, init]) =>
        String(input) === `${URL_ACTIONS}/refresh` && init?.method === "POST"
    )
  ).toBe(true);
});

test("blocks Refresh while the action settings have unsaved changes", async () => {
  mockFetch({ [URL_ACTIONS]: { default_policy: null, actions } });
  const u = user();
  render(
    <IntegrationActionsTab
      integration={makeDetail({ auth_mode: "none", auth_method: null })}
      onOpenConfiguration={jest.fn()}
    />
  );
  const refresh = await screen.findByRole("button", { name: copy.refresh });
  expect(refresh).toBeEnabled();
  await u.click(
    within(rowOf("List issues")).getByRole("button", {
      name: labels.deny.label,
    })
  );
  expect(refresh).toBeDisabled();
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
  expect(onOpenConfiguration).toHaveBeenCalled();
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
  await screen.findByText("Write Actions");
  expect(
    screen.queryByRole("button", { name: copy.refresh })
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
    const auto = await waitFor(() =>
      within(rowOf("List issues")).getByRole("button", {
        name: labels.auto.label,
      })
    );
    // The name is in the tooltip only, so the action name keeps the row.
    await waitFor(() => expect(auto).not.toHaveTextContent(labels.auto.label));
    await u.hover(auto);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      labels.auto.description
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

  await u.click(
    screen.getByRole("combobox", {
      name: messages.actionPolicies.setPermissions,
    })
  );
  await u.click(
    await screen.findByRole("option", { name: labels.always.label })
  );
  await u.click(screen.getByRole("button", { name: copy.save }));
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
  expect(screen.queryByText("Write Actions")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.refresh })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("textbox", { name: copy.search })
  ).not.toBeInTheDocument();
});
