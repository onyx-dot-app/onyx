import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import AlwaysAllowList from "@/sections/plugins/AlwaysAllowList";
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

afterEach(() => jest.restoreAllMocks());

test("lets a user clear a saved grant after the admin stops new grants", async () => {
  const fetchMock = mockFetch({
    [URL_POLICIES]: policies(false, "allow"),
    [`PUT ${URL_POLICIES}`]: policies(false, null),
  });
  const u = setupUser();
  render(<AlwaysAllowList integrationId={1} />);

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
  render(<AlwaysAllowList integrationId={1} />);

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
  render(<AlwaysAllowList integrationId={1} />);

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
  render(<AlwaysAllowList integrationId={1} />);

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
  render(<AlwaysAllowList integrationId={1} />);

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
  render(<AlwaysAllowList integrationId={1} />);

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
  render(<AlwaysAllowList integrationId={1} />);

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
  render(<AlwaysAllowList integrationId={1} />);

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

test("blocked actions are a count, not rows", async () => {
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
  render(<AlwaysAllowList integrationId={1} />);

  expect(await screen.findByText("List issues")).toBeVisible();
  expect(screen.queryByText("Delete issue")).not.toBeInTheDocument();
  expect(screen.getByText("1 action is blocked by your admin.")).toBeVisible();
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
  render(<AlwaysAllowList integrationId={1} />);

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
  render(<AlwaysAllowList integrationId={1} />);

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
  render(<AlwaysAllowList integrationId={1} />);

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
  render(<AlwaysAllowList integrationId={1} />);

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
  const first = render(<AlwaysAllowList integrationId={1} />);
  await u.click(
    within(await screen.findByRole("group", { name: choiceName })).getByRole(
      "button",
      { name: "Allow" }
    )
  );
  await waitFor(() => expect(puts()).toHaveLength(1));
  first.unmount();

  render(<AlwaysAllowList integrationId={1} />);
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
