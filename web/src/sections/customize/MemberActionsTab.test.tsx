import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import MemberActionsTab from "@/sections/customize/MemberActionsTab";
import messages from "@/i18n/messages/en.json";
import {
  makeAction,
  mockFetch,
  requestBody,
} from "@tests/setup/integrationTestUtils";
import type {
  MemberActionPolicies,
  EffectivePolicy,
} from "@/lib/integrations/types";

const URL_POLICIES = "/api/action-policies/integration/1";
const copy = messages.plugins.member.alwaysAllow;
const actionsCopy = messages.admin.integrations.detail.actions;
const labels = messages.actions.policyToggle;
const choiceName = copy.choice.replace("{name}", "List issues");

function policies(
  usersCanSave: boolean,
  userPolicy: EffectivePolicy | null
): MemberActionPolicies {
  return {
    users_can_save_always_allow: usersCanSave,
    actions: [
      {
        ...makeAction({ effective_admin_policy: "ask" }),
        user_policy: userPolicy,
      },
    ],
  };
}

/** The cell of the "Admin Setting" column in the row of the named action. */
async function adminCell(actionName: string): Promise<HTMLElement> {
  const row = await screen.findByRole("row", { name: new RegExp(actionName) });
  const column = screen
    .getAllByRole("columnheader")
    .findIndex((header) => header.textContent === copy.columns.admin);
  const cell = within(row).getAllByRole("cell")[column];
  if (!cell) throw new Error(`No admin cell for ${actionName}`);
  return cell;
}

afterEach(() => jest.restoreAllMocks());

test("example policies disable both row and bulk changes", async () => {
  const integrationId = 9860000001;
  const fetchMock = mockFetch({
    [`/api/action-policies/integration/${integrationId}`]: policies(
      true,
      "allow"
    ),
  });
  render(<MemberActionsTab integrationId={integrationId} />);
  for (const name of [choiceName, copy.setAll.label]) {
    const group = await screen.findByRole("group", { name });
    for (const button of within(group).getAllByRole("button")) {
      expect(button).toBeDisabled();
      button.click();
    }
  }
  expect(fetchMock.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(
    false
  );
});

test("lets a user clear a saved grant after the admin stops new grants", async () => {
  const fetchMock = mockFetch({
    [URL_POLICIES]: policies(false, "allow"),
    [`PUT ${URL_POLICIES}`]: policies(false, null),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const choice = await screen.findByRole("group", { name: choiceName });
  expect(within(choice).getByRole("button", { name: "Allow" })).toHaveAttribute(
    "aria-pressed",
    "true"
  );
  await u.click(within(choice).getByRole("button", { name: "Ask" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_POLICIES)).toEqual({
      actions: { 1: "ask" },
    })
  );
});

test("clicking the selected Allow of a saved grant saves nothing", async () => {
  const fetchMock = mockFetch({ [URL_POLICIES]: policies(false, "allow") });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const choice = await screen.findByRole("group", { name: choiceName });
  await u.click(within(choice).getByRole("button", { name: "Allow" }));

  expect(fetchMock.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(
    false
  );
});

test("Ask on an action the admin asks for is saved as the user's own", async () => {
  const fetchMock = mockFetch({
    [URL_POLICIES]: policies(true, null),
    [`PUT ${URL_POLICIES}`]: policies(true, "ask"),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const choice = await screen.findByRole("group", { name: choiceName });
  await u.click(within(choice).getByRole("button", { name: "Ask" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_POLICIES)).toEqual({
      actions: { 1: "ask" },
    })
  );
});

test("Set all leaves out an unavailable action, which is hidden", async () => {
  const fetchMock = mockFetch({
    [URL_POLICIES]: {
      users_can_save_always_allow: true,
      actions: [
        { ...makeAction({ effective_admin_policy: "ask" }), user_policy: null },
        {
          ...makeAction({
            id: 2,
            key: "create_issue",
            display_name: "Create issue",
            effective_admin_policy: "ask",
            available: false,
          }),
          user_policy: null,
        },
      ],
    },
    [`PUT ${URL_POLICIES}`]: policies(true, "allow"),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const setAll = await screen.findByRole("group", { name: copy.setAll.label });
  expect(screen.queryByText("Create issue")).not.toBeInTheDocument();
  await u.click(within(setAll).getByRole("button", { name: "Allow" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_POLICIES)).toEqual({
      actions: { 1: "allow" },
    })
  );
});

test("offers no new grant when the admin stops new grants", async () => {
  mockFetch({ [URL_POLICIES]: policies(false, null) });
  render(<MemberActionsTab integrationId={1} />);

  const choice = await screen.findByRole("group", { name: choiceName });
  expect(within(choice).getByRole("button", { name: "Allow" })).toBeDisabled();
  expect(within(choice).getByRole("button", { name: "Ask" })).toHaveAttribute(
    "aria-pressed",
    "true"
  );
});

test("Set all allows every action the user can change in one save", async () => {
  const fetchMock = mockFetch({
    [URL_POLICIES]: {
      users_can_save_always_allow: true,
      actions: [
        { ...makeAction({ effective_admin_policy: "ask" }), user_policy: null },
        {
          ...makeAction({
            id: 2,
            key: "create_issue",
            display_name: "Create issue",
            effective_admin_policy: "ask",
          }),
          user_policy: null,
        },
        {
          ...makeAction({
            id: 3,
            key: "delete_issue",
            display_name: "Delete issue",
            effective_admin_policy: "blocked",
          }),
          user_policy: null,
        },
      ],
    },
    [`PUT ${URL_POLICIES}`]: policies(true, "allow"),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const setAll = await screen.findByRole("group", { name: copy.setAll.label });
  await u.click(within(setAll).getByRole("button", { name: "Allow" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_POLICIES)).toEqual({
      actions: { 1: "allow", 2: "allow" },
    })
  );
});

test("Set all leaves out a saved grant that the server would reject", async () => {
  const fetchMock = mockFetch({
    [URL_POLICIES]: {
      users_can_save_always_allow: false,
      actions: [
        {
          ...makeAction({ effective_admin_policy: "ask" }),
          user_policy: "allow",
        },
        {
          ...makeAction({
            id: 2,
            key: "create_issue",
            display_name: "Create issue",
            effective_admin_policy: "allow",
          }),
          user_policy: "ask",
        },
      ],
    },
    [`PUT ${URL_POLICIES}`]: policies(false, "allow"),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const setAll = await screen.findByRole("group", { name: copy.setAll.label });
  await u.click(within(setAll).getByRole("button", { name: "Allow" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_POLICIES)).toEqual({
      actions: { 2: "allow" },
    })
  );
});

test("a user can block an action the admin allows", async () => {
  const fetchMock = mockFetch({
    [URL_POLICIES]: {
      users_can_save_always_allow: false,
      actions: [
        {
          ...makeAction({ effective_admin_policy: "allow" }),
          user_policy: null,
        },
      ],
    },
    [`PUT ${URL_POLICIES}`]: policies(false, "blocked"),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const choice = await screen.findByRole("group", { name: choiceName });
  expect(within(choice).getByRole("button", { name: "Allow" })).toHaveAttribute(
    "aria-pressed",
    "true"
  );
  await u.click(within(choice).getByRole("button", { name: "Blocked" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_POLICIES)).toEqual({
      actions: { 1: "blocked" },
    })
  );
  expect(
    await within(choice).findByRole("button", { name: "Blocked" })
  ).toHaveAttribute("aria-pressed", "true");
});

test("an action the admin blocks shows Blocked, read-only, with no setting of the user's, and the count", async () => {
  mockFetch({
    [URL_POLICIES]: {
      users_can_save_always_allow: true,
      actions: [
        { ...makeAction({ effective_admin_policy: "ask" }), user_policy: null },
        {
          ...makeAction({
            id: 3,
            key: "delete_issue",
            display_name: "Delete issue",
            effective_admin_policy: "blocked",
          }),
          user_policy: null,
        },
      ],
    },
  });
  render(<MemberActionsTab integrationId={1} />);

  const blocked = await adminCell("Delete issue");
  expect(blocked).toHaveTextContent(labels.deny.label);
  expect(within(blocked).queryByRole("group")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("group", {
      name: copy.choice.replace("{name}", "Delete issue"),
    })
  ).not.toBeInTheDocument();
  expect(screen.getByRole("group", { name: choiceName })).toBeVisible();
  expect(screen.getByText("1 action is blocked by your admin.")).toBeVisible();
});

test("each row shows the admin's setting as text beside the user's own choice", async () => {
  mockFetch({ [URL_POLICIES]: policies(true, "blocked") });
  render(<MemberActionsTab integrationId={1} />);

  const admin = await adminCell("List issues");
  expect(admin).toHaveTextContent(labels.ask.label);
  expect(within(admin).queryByRole("group")).not.toBeInTheDocument();
  expect(
    within(screen.getByRole("group", { name: choiceName })).getByRole(
      "button",
      { name: labels.deny.label }
    )
  ).toHaveAttribute("aria-pressed", "true");
  expect(
    screen.getByRole("columnheader", { name: copy.columns.admin })
  ).toBeVisible();
  expect(
    screen.getByRole("columnheader", { name: copy.columns.yours })
  ).toBeVisible();
});

test("lists ten actions a page with the search, the type filter and the type badges, and no selection", async () => {
  const many: MemberActionPolicies = {
    users_can_save_always_allow: true,
    actions: Array.from({ length: 12 }, (_, index) => ({
      ...makeAction({
        id: index + 1,
        key: `action_${index + 1}`,
        display_name: `Action ${index + 1}`,
        description: `Does thing ${index + 1}`,
        read_only: index < 9,
        effective_admin_policy: "ask",
      }),
      user_policy: null,
    })),
  };
  mockFetch({ [URL_POLICIES]: many });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const shownChoices = () =>
    screen
      .getAllByRole("group", { name: /^How Action \d+ runs$/ })
      .map((group) => group.getAttribute("aria-label"));
  await screen.findByRole("group", { name: "How Action 1 runs" });
  expect(shownChoices()).toHaveLength(10);
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(
    screen.getAllByText(actionsCopy.badge.readOnly).length
  ).toBeGreaterThan(0);
  await u.click(screen.getByRole("button", { name: "Next page" }));
  expect(shownChoices()).toEqual(["How Action 11 runs", "How Action 12 runs"]);

  await u.click(
    screen.getByRole("combobox", { name: actionsCopy.filter.label })
  );
  expect(
    screen.queryByRole("option", { name: actionsCopy.filter.unknown })
  ).not.toBeInTheDocument();
  await u.click(screen.getByRole("option", { name: actionsCopy.badge.write }));
  expect(shownChoices()).toEqual([
    "How Action 10 runs",
    "How Action 11 runs",
    "How Action 12 runs",
  ]);
  await u.type(screen.getByLabelText("Search 3 actions"), "thing 12");
  expect(shownChoices()).toEqual(["How Action 12 runs"]);
});

test("a choice shows at once and leaves the other rows usable while it saves", async () => {
  const twoActions: MemberActionPolicies = {
    users_can_save_always_allow: true,
    actions: [
      { ...makeAction({ effective_admin_policy: "allow" }), user_policy: null },
      {
        ...makeAction({
          id: 2,
          key: "create_issue",
          display_name: "Create issue",
          read_only: false,
          effective_admin_policy: "ask",
        }),
        user_policy: null,
      },
    ],
  };
  let finishSave: (body: MemberActionPolicies) => void = () => undefined;
  mockFetch({
    [URL_POLICIES]: twoActions,
    [`PUT ${URL_POLICIES}`]: () =>
      new Promise<MemberActionPolicies>((resolve) => (finishSave = resolve)),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const listIssues = await screen.findByRole("group", { name: choiceName });
  await u.click(within(listIssues).getByRole("button", { name: "Ask" }));

  expect(
    within(listIssues).getByRole("button", { name: "Ask" })
  ).toHaveAttribute("aria-pressed", "true");
  const createIssue = screen.getByRole("group", {
    name: copy.choice.replace("{name}", "Create issue"),
  });
  expect(
    within(createIssue).getByRole("button", { name: "Blocked" })
  ).toBeEnabled();
  finishSave({
    ...twoActions,
    actions: twoActions.actions.map((action) =>
      action.key === "list_issues" ? { ...action, user_policy: "ask" } : action
    ),
  });
});

test("a choice that fails to save goes back", async () => {
  mockFetch({
    [URL_POLICIES]: policies(true, null),
    [`PUT ${URL_POLICIES}`]: () => new Response("{}", { status: 500 }),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const choice = await screen.findByRole("group", { name: choiceName });
  await u.click(within(choice).getByRole("button", { name: "Blocked" }));

  await waitFor(() =>
    expect(within(choice).getByRole("button", { name: "Ask" })).toHaveAttribute(
      "aria-pressed",
      "true"
    )
  );
  expect(
    within(choice).getByRole("button", { name: "Blocked" })
  ).toHaveAttribute("aria-pressed", "false");
});

test("a second choice on the same action saves after the first one", async () => {
  const finishes: Array<() => void> = [];
  const fetchMock = mockFetch({
    [URL_POLICIES]: policies(true, null),
    [`PUT ${URL_POLICIES}`]: (init?: RequestInit) =>
      new Promise<MemberActionPolicies>((resolve) =>
        finishes.push(() => {
          const body = JSON.parse(String(init?.body)) as {
            actions: Record<number, EffectivePolicy>;
          };
          resolve(policies(true, body.actions[1] ?? null));
        })
      ),
  });
  const puts = () =>
    fetchMock.mock.calls
      .filter(([, init]) => init?.method === "PUT")
      .map(([, init]) => JSON.parse(String(init?.body)));
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const choice = await screen.findByRole("group", { name: choiceName });
  await u.click(within(choice).getByRole("button", { name: "Allow" }));
  await u.click(within(choice).getByRole("button", { name: "Blocked" }));

  expect(
    within(choice).getByRole("button", { name: "Blocked" })
  ).toHaveAttribute("aria-pressed", "true");
  await waitFor(() => expect(puts()).toHaveLength(1));
  expect(puts()[0]).toEqual({ actions: { 1: "allow" } });

  finishes[0]?.();
  await waitFor(() => expect(puts()).toHaveLength(2));
  expect(puts()[1]).toEqual({ actions: { 1: "blocked" } });
  finishes[1]?.();
  await waitFor(() =>
    expect(
      within(choice).getByRole("button", { name: "Blocked" })
    ).toHaveAttribute("aria-pressed", "true")
  );
});

test("a choice on another row keeps the one still saving, and a failed save shows what the server saved", async () => {
  let saved: MemberActionPolicies = {
    users_can_save_always_allow: true,
    actions: [
      { ...makeAction({ effective_admin_policy: "ask" }), user_policy: null },
      {
        ...makeAction({
          id: 2,
          key: "create_issue",
          display_name: "Create issue",
          effective_admin_policy: "ask",
        }),
        user_policy: null,
      },
    ],
  };
  const replies: Array<(ok: boolean) => void> = [];
  mockFetch({
    [URL_POLICIES]: () => saved,
    [`PUT ${URL_POLICIES}`]: (init?: RequestInit) =>
      new Promise<MemberActionPolicies | Response>((resolve) =>
        replies.push((ok) => {
          if (!ok) return resolve(new Response("{}", { status: 500 }));
          const body = JSON.parse(String(init?.body)) as {
            actions: Record<number, EffectivePolicy>;
          };
          saved = {
            ...saved,
            actions: saved.actions.map((action) =>
              action.id in body.actions
                ? { ...action, user_policy: body.actions[action.id] ?? null }
                : action
            ),
          };
          resolve(saved);
        })
      ),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const listIssues = await screen.findByRole("group", { name: choiceName });
  const createIssue = screen.getByRole("group", {
    name: copy.choice.replace("{name}", "Create issue"),
  });
  await u.click(within(listIssues).getByRole("button", { name: "Allow" }));
  await u.click(within(createIssue).getByRole("button", { name: "Blocked" }));
  expect(
    within(listIssues).getByRole("button", { name: "Allow" })
  ).toHaveAttribute("aria-pressed", "true");

  await waitFor(() => expect(replies).toHaveLength(1));
  replies[0]?.(true);
  await waitFor(() => expect(replies).toHaveLength(2));
  replies[1]?.(false);

  await waitFor(() =>
    expect(
      within(createIssue).getByRole("button", { name: "Ask" })
    ).toHaveAttribute("aria-pressed", "true")
  );
  await waitFor(() =>
    expect(
      within(listIssues).getByRole("button", { name: "Allow" })
    ).toHaveAttribute("aria-pressed", "true")
  );
});

test("a choice after the list opens again still saves after the earlier one", async () => {
  const finishes: Array<() => void> = [];
  const fetchMock = mockFetch({
    [URL_POLICIES]: policies(true, null),
    [`PUT ${URL_POLICIES}`]: (init?: RequestInit) =>
      new Promise<MemberActionPolicies>((resolve) =>
        finishes.push(() => {
          const body = JSON.parse(String(init?.body)) as {
            actions: Record<number, EffectivePolicy>;
          };
          resolve(policies(true, body.actions[1] ?? null));
        })
      ),
  });
  const puts = () =>
    fetchMock.mock.calls.filter(([, init]) => init?.method === "PUT");
  const u = setupUser();
  const first = render(<MemberActionsTab integrationId={1} />);
  await u.click(
    within(await screen.findByRole("group", { name: choiceName })).getByRole(
      "button",
      { name: "Allow" }
    )
  );
  await waitFor(() => expect(puts()).toHaveLength(1));
  first.unmount();

  render(<MemberActionsTab integrationId={1} />);
  await u.click(
    within(await screen.findByRole("group", { name: choiceName })).getByRole(
      "button",
      { name: "Blocked" }
    )
  );
  expect(puts()).toHaveLength(1);

  finishes[0]?.();
  await waitFor(() => expect(puts()).toHaveLength(2));
  finishes[1]?.();
  await waitFor(() =>
    expect(
      within(screen.getByRole("group", { name: choiceName })).getByRole(
        "button",
        { name: "Blocked" }
      )
    ).toHaveAttribute("aria-pressed", "true")
  );
});

test.each([
  ["Ping", "ping"],
  ["reset_cache", "Reset cache"],
  ["Echo", "echo."],
  ["List-Issues", "list issues"],
])(
  "a description that only repeats the name %s (%s) does not show",
  async (name, description) => {
    mockFetch({
      [URL_POLICIES]: {
        users_can_save_always_allow: true,
        actions: [
          {
            ...makeAction({ display_name: name, description }),
            user_policy: null,
          },
        ],
      },
    });
    render(<MemberActionsTab integrationId={1} />);

    expect(await screen.findByText(name)).toBeVisible();
    expect(screen.queryByText(description)).not.toBeInTheDocument();
  }
);

function readAndWrite(writePolicy: EffectivePolicy | null) {
  return {
    users_can_save_always_allow: true,
    actions: [
      { ...makeAction({ effective_admin_policy: "ask" }), user_policy: null },
      {
        ...makeAction({
          id: 2,
          key: "create_issue",
          display_name: "Create issue",
          description: "Make an issue",
          read_only: false,
          effective_admin_policy: "ask",
        }),
        user_policy: writePolicy,
      },
    ],
  };
}

test("Set all acts on and shows only the actions the type filter shows", async () => {
  const fetchMock = mockFetch({
    [URL_POLICIES]: readAndWrite("allow"),
    [`PUT ${URL_POLICIES}`]: readAndWrite("allow"),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  // A new type filter opens the table again on page 1, with a new header.
  const setAll = () => screen.getByRole("group", { name: copy.setAll.label });
  await screen.findByRole("group", { name: copy.setAll.label });
  await u.click(
    screen.getByRole("combobox", { name: actionsCopy.filter.label })
  );
  await u.click(screen.getByRole("option", { name: actionsCopy.badge.write }));
  // The one write action is on Allow, so Set all shows Allow.
  expect(
    within(setAll()).getByRole("button", { name: "Allow" })
  ).toHaveAttribute("aria-pressed", "true");

  await u.click(
    screen.getByRole("combobox", { name: actionsCopy.filter.label })
  );
  await u.click(
    screen.getByRole("option", { name: actionsCopy.badge.readOnly })
  );
  await u.click(within(setAll()).getByRole("button", { name: "Allow" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_POLICIES)).toEqual({
      actions: { 1: "allow" },
    })
  );
});

test("Set all acts only on the actions the search shows", async () => {
  const fetchMock = mockFetch({
    [URL_POLICIES]: readAndWrite(null),
    [`PUT ${URL_POLICIES}`]: readAndWrite("blocked"),
  });
  const u = setupUser();
  render(<MemberActionsTab integrationId={1} />);

  const setAll = await screen.findByRole("group", { name: copy.setAll.label });
  await u.type(screen.getByLabelText("Search 2 actions"), "create");
  await u.click(within(setAll).getByRole("button", { name: "Blocked" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", URL_POLICIES)).toEqual({
      actions: { 2: "blocked" },
    })
  );
});
