import { useState } from "react";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import AgentIntegrationsSection from "@/sections/agents/AgentIntegrationsSection";
import type { AgentIntegrationDraft } from "@/lib/agents/integrations";
import type { AgentCatalogIntegration } from "@/lib/integrations/types";
import messages from "@/i18n/messages/en.json";
import { makeAction, mockFetch } from "@tests/setup/integrationTestUtils";

let mockManage = false;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockManage,
    isScopedManager: false,
  }),
}));

Element.prototype.scrollIntoView = jest.fn();

const copy = messages.agents.editor.integrations;
const CATALOG = "/api/integrations/agent-catalog";

function linear(
  overrides: Partial<AgentCatalogIntegration> = {}
): AgentCatalogIntegration {
  return {
    id: 7,
    name: "Linear",
    description: "Issues and projects",
    kind: "mcp",
    shape: "mcp_server",
    users_can_save_always_allow: true,
    actions: [
      makeAction(),
      makeAction({
        id: 2,
        key: "create_issue",
        display_name: "Create issue",
        description: "Create an issue",
        read_only: false,
        default_policy: "ask",
        effective_admin_policy: "ask",
      }),
      makeAction({
        id: 3,
        key: "delete_issue",
        display_name: "Delete issue",
        description: "Delete an issue",
        read_only: false,
        default_policy: "ask",
        admin_policy: "blocked",
        effective_admin_policy: "blocked",
      }),
    ],
    ...overrides,
  };
}

const jira = linear({
  id: 8,
  name: "Jira",
  description: null,
  actions: [],
});

function draft(
  overrides: Partial<AgentIntegrationDraft> = {}
): AgentIntegrationDraft {
  return {
    integration_id: 7,
    integration_name: "Linear",
    default: "inherit",
    actions: {},
    argument_overrides: [],
    ...overrides,
  };
}

interface HarnessProps {
  initial: AgentIntegrationDraft[];
  onChange: (value: AgentIntegrationDraft[]) => void;
}

function Harness({ initial, onChange }: HarnessProps) {
  const [value, setValue] = useState(initial);
  return (
    <AgentIntegrationsSection
      value={value}
      onChange={(next) => {
        setValue(next);
        onChange(next);
      }}
    />
  );
}

function setup(
  initial: AgentIntegrationDraft[],
  catalog: AgentCatalogIntegration[] = [linear(), jira]
) {
  mockFetch({ [CATALOG]: catalog });
  const onChange = jest.fn();
  render(<Harness initial={initial} onChange={onChange} />);
  return onChange;
}

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

const labels = messages.actions.policyToggle;
const actionsCopy = messages.admin.integrations.detail.actions;
const POLICIES = [labels.always.label, labels.ask.label, labels.deny.label];

/** The policy toggle of an action, or of the default when `name` is the
 * default's label. */
function toggle(name: string): HTMLElement {
  return screen.getByRole("group", { name });
}

function pressed(name: string): string[] {
  return within(toggle(name))
    .getAllByRole("button")
    .filter((button) => button.getAttribute("aria-pressed") === "true")
    .map((button) => button.textContent ?? "");
}

function allowButton(name: string): HTMLElement {
  return within(toggle(name)).getByRole("button", {
    name: labels.always.label,
  });
}

async function press(name: string, policy: string) {
  await user().click(
    within(toggle(name)).getByRole("button", { name: policy })
  );
}

function followMenu(action: string): HTMLElement {
  return screen.getByRole("button", { name: `Other settings for ${action}` });
}

/** The choices of the menu that follow another setting, and the selected one. */
async function followChoices(
  action: string
): Promise<{ titles: string[]; selected: string[] }> {
  await user().click(followMenu(action));
  const listbox = await screen.findByRole("listbox");
  const options = within(listbox).getAllByRole("option");
  const result = {
    titles: options.map((option) => option.textContent ?? ""),
    selected: options
      .filter((option) => option.getAttribute("aria-selected") === "true")
      .map((option) => option.textContent ?? ""),
  };
  await user().keyboard("{Escape}");
  return result;
}

async function follow(action: string, choice: string) {
  const u = user();
  await u.click(followMenu(action));
  await u.click(await screen.findByRole("option", { name: choice }));
}

async function optionsOf(name: string): Promise<string[]> {
  await user().click(screen.getByRole("combobox", { name }));
  const listbox = await screen.findByRole("listbox");
  const titles = within(listbox)
    .getAllByRole("option")
    .map((option) => option.textContent ?? "");
  await user().keyboard("{Escape}");
  return titles;
}

async function pick(name: string, option: string) {
  const u = user();
  await u.click(screen.getByRole("combobox", { name }));
  await u.click(await screen.findByRole("option", { name: option }));
}

/** Opens the card of an integration that the agent had at the start. */
async function expand(integration: string, actionCount: number) {
  const card = await screen.findByRole("region", { name: integration });
  await user().click(
    within(card).getByRole("button", {
      name: `${actionCount} action${actionCount === 1 ? "" : "s"}`,
    })
  );
  return card;
}

afterEach(() => {
  jest.restoreAllMocks();
  mockManage = false;
});

test("adds an integration from the catalog with every action inherited", async () => {
  const onChange = setup([]);
  await screen.findByRole("combobox", { name: copy.add.placeholder });
  await pick(copy.add.placeholder, "Linear");

  expect(onChange).toHaveBeenLastCalledWith([draft()]);
  // An added integration starts open.
  expect(await screen.findByText("Issues and projects")).toBeInTheDocument();
  expect(screen.getByText("List issues")).toBeInTheDocument();
  expect(screen.getByText("Create issue")).toBeInTheDocument();
  expect(await optionsOf(copy.add.placeholder)).toEqual(["Jira"]);
});

test("shows the integration logo and name in the header of a folded card", async () => {
  setup([draft()]);
  const card = await screen.findByRole("region", { name: "Linear" });
  expect(within(card).getByText("Linear")).toBeInTheDocument();
  expect(within(card).getByText("Issues and projects")).toBeInTheDocument();
  expect(card.querySelector("svg")).not.toBeNull();
  // The saved integration starts folded, with its action count.
  expect(screen.queryByText("List issues")).not.toBeInTheDocument();
  await expand("Linear", 3);
  expect(within(card).getByText("List issues")).toBeInTheDocument();
});

test("removes an integration", async () => {
  const onChange = setup([draft()]);
  await user().click(
    await screen.findByRole("button", { name: "Remove Linear" })
  );
  expect(onChange).toHaveBeenLastCalledWith([]);
  expect(screen.queryByRole("region", { name: "Linear" })).toBeNull();
});

test("keeps an integration the user cannot see, with its settings", async () => {
  const onChange = setup(
    [draft({ integration_id: 99, integration_name: "Hidden app" })],
    [jira]
  );
  expect(await screen.findByText("Hidden app")).toBeInTheDocument();
  expect(screen.getByText(copy.notVisible)).toBeInTheDocument();
  expect(onChange).not.toHaveBeenCalled();
});

test("says when no integration is available", async () => {
  setup([], []);
  expect(await screen.findByText(copy.empty)).toBeInTheDocument();
});

test("offers the agent default and four choices, and sets each action", async () => {
  const onChange = setup([draft()]);
  await expand("Linear", 3);
  const createIssue = "Setting for Create issue";
  expect(
    within(toggle(createIssue))
      .getAllByRole("button")
      .map((button) => button.textContent)
  ).toEqual(POLICIES);
  expect(pressed(createIssue)).toEqual([]);
  expect(await followChoices("Create issue")).toEqual({
    titles: [copy.choice.agentDefault, copy.choice.inherit],
    selected: [copy.choice.agentDefault],
  });

  await press(createIssue, "Blocked");
  expect(onChange).toHaveBeenLastCalledWith([
    draft({ actions: { 2: "blocked" } }),
  ]);
  expect(pressed(createIssue)).toEqual(["Blocked"]);
  await press(createIssue, "Allow");
  expect(onChange).toHaveBeenLastCalledWith([
    draft({ actions: { 2: "allow" } }),
  ]);
  await press(createIssue, "Ask");
  expect(onChange).toHaveBeenLastCalledWith([draft({ actions: { 2: "ask" } })]);
  await follow("Create issue", copy.choice.inherit);
  expect(onChange).toHaveBeenLastCalledWith([
    draft({ actions: { 2: "inherit" } }),
  ]);
  expect(pressed(createIssue)).toEqual([]);
  await follow("Create issue", copy.choice.agentDefault);
  expect(onChange).toHaveBeenLastCalledWith([draft()]);
});

test("shows a migrated inherit action as the integration setting under a blocked default", async () => {
  setup([draft({ default: "blocked", actions: { 1: "inherit" } })]);
  await expand("Linear", 3);
  expect(pressed("Setting for List issues")).toEqual([]);
  expect((await followChoices("List issues")).selected).toEqual([
    copy.choice.inherit,
  ]);
  expect(screen.getByText("Allows (integration setting)")).toBeInTheDocument();
  expect((await followChoices("Create issue")).selected).toEqual([
    copy.choice.agentDefault,
  ]);
  expect(screen.getAllByText("Blocked (agent default)")).toHaveLength(2);
});

test("hides an unavailable action and keeps its setting", async () => {
  const onChange = setup(
    [draft({ actions: { 3: "blocked" } })],
    [
      linear({
        actions: linear().actions.map((action) =>
          action.id === 3 ? { ...action, available: false } : action
        ),
      }),
    ]
  );
  await expand("Linear", 2);
  expect(screen.queryByText("Delete issue")).not.toBeInTheDocument();
  await press("Setting for Create issue", "Ask");
  expect(onChange).toHaveBeenLastCalledWith([
    draft({ actions: { 3: "blocked", 2: "ask" } }),
  ]);
});

test("sets the default for other actions", async () => {
  const onChange = setup([draft()]);
  await expand("Linear", 3);
  const defaultRow = "Default setting for Linear";
  expect(screen.getByText(actionsCopy.default.title)).toBeInTheDocument();
  expect(screen.getByText(copy.default.unset)).toBeInTheDocument();
  expect(pressed(defaultRow)).toEqual([]);
  expect(allowButton(defaultRow)).toBeEnabled();
  expect(
    screen.queryByRole("button", { name: actionsCopy.default.clear })
  ).toBeNull();

  await press(defaultRow, "Ask");
  expect(onChange).toHaveBeenLastCalledWith([draft({ default: "ask" })]);
  expect(pressed(defaultRow)).toEqual(["Ask"]);
  expect(screen.getAllByText("Asks (agent default)")).toHaveLength(2);
  expect(screen.getByText(actionsCopy.default.description)).toBeInTheDocument();

  // Clear goes back to the integration setting.
  await user().click(
    screen.getByRole("button", { name: actionsCopy.default.clear })
  );
  expect(onChange).toHaveBeenLastCalledWith([draft()]);
  expect(pressed(defaultRow)).toEqual([]);
});

test("does not offer Allow on an action the admin blocked", async () => {
  setup([draft()]);
  await expand("Linear", 3);
  const deleteIssue = "Setting for Delete issue";
  expect(allowButton(deleteIssue)).toBeDisabled();
  expect(
    within(toggle(deleteIssue)).getByRole("button", { name: "Ask" })
  ).toBeEnabled();
  expect(await followChoices("Delete issue")).toEqual({
    titles: [copy.choice.agentDefault, copy.choice.inherit],
    selected: [copy.choice.agentDefault],
  });
  expect(screen.getAllByLabelText(copy.lock.adminBlocked)).toHaveLength(1);
});

test("does not offer Allow when users cannot save Always allow", async () => {
  setup([draft()], [linear({ users_can_save_always_allow: false })]);
  await expand("Linear", 3);
  expect(allowButton("Setting for Create issue")).toBeDisabled();
  expect(allowButton("Setting for List issues")).toBeDisabled();
  expect(allowButton("Default setting for Linear")).toBeDisabled();
  // The reason and the hint show once for the integration.
  expect(screen.getAllByText(copy.lock.adminFinal)).toHaveLength(1);
  expect(screen.getAllByText(copy.askHintAdminOnly)).toHaveLength(1);
});

test("does not offer Allow on an action that always asks", async () => {
  setup(
    [draft()],
    [
      linear({
        kind: "api",
        shape: "openapi",
        actions: [
          makeAction({
            key: "unspecified",
            display_name: "Any request",
            default_policy: "ask",
            effective_admin_policy: "ask",
            always_asks: true,
          }),
        ],
      }),
    ]
  );
  await expand("Linear", 1);
  expect(allowButton("Setting for Any request")).toBeDisabled();
  expect(screen.getByText(actionsCopy.alwaysAsks)).toBeInTheDocument();
  expect(screen.queryByText(copy.askHint)).not.toBeInTheDocument();
});

test("keeps showing a migrated Allow on a locked action and lets the owner change it", async () => {
  const onChange = setup([draft({ actions: { 3: "allow" } })]);
  await expand("Linear", 3);
  const deleteIssue = "Setting for Delete issue";
  expect(pressed(deleteIssue)).toEqual(["Allow"]);
  expect(allowButton(deleteIssue)).toBeEnabled();
  expect(screen.getByText("Blocked (integration setting)")).toBeInTheDocument();
  await press(deleteIssue, "Blocked");
  expect(onChange).toHaveBeenLastCalledWith([
    draft({ actions: { 3: "blocked" } }),
  ]);
  expect(allowButton(deleteIssue)).toBeDisabled();
});

test("tells the owner to change an agent Ask that the integration allows", async () => {
  mockManage = true;
  setup([draft({ actions: { 1: "ask" } })]);
  await expand("Linear", 3);
  expect(screen.getByText("Asks (agent setting)")).toBeInTheDocument();
  expect(screen.getAllByText(copy.askHintAgent)).toHaveLength(1);
  expect(screen.getAllByText(copy.askHint)).toHaveLength(1);
  // Only the Ask of the integration links to its Actions tab.
  expect(
    screen.getAllByRole("link", { name: "Open Linear actions" })
  ).toHaveLength(1);
});

test("shows the hint and the link once for the integration, not once for each action", async () => {
  mockManage = true;
  setup(
    [draft({ default: "inherit" })],
    [
      linear({
        actions: linear().actions.map((action) =>
          action.id === 1
            ? { ...action, effective_admin_policy: "ask" as const }
            : action
        ),
      }),
    ]
  );
  await expand("Linear", 3);
  expect(screen.getAllByText("Asks (integration setting)")).toHaveLength(2);
  expect(screen.getAllByText(copy.askHint)).toHaveLength(1);
  expect(
    screen.getAllByRole("link", { name: "Open Linear actions" })
  ).toHaveLength(1);
});

test("names the agent setting in the hint for an integration Ask that the agent can allow", async () => {
  setup([draft()]);
  await expand("Linear", 3);
  expect(allowButton("Setting for Create issue")).toBeEnabled();
  expect(screen.getByText(copy.askHint)).toHaveTextContent(
    /change the agent setting/
  );
});

test("leaves out Always allow from the agent hint when users cannot save it", async () => {
  setup(
    [draft({ actions: { 1: "ask" } })],
    [linear({ users_can_save_always_allow: false })]
  );
  await expand("Linear", 3);
  expect(screen.getByText("Asks (agent setting)")).toBeInTheDocument();
  expect(screen.getAllByText(copy.askHintAgentOnly)).toHaveLength(1);
});

test("links an admin to the Actions tab of the integration", async () => {
  mockManage = true;
  setup([draft()]);
  await expand("Linear", 3);
  expect(
    screen.getByRole("link", { name: "Open Linear actions" })
  ).toHaveAttribute("href", "/admin/integrations/7?tab=actions");
});
