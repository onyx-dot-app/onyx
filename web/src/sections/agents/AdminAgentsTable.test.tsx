import { useState } from "react";
import { useSWRConfig } from "swr";
import {
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import AdminAgentsTable, {
  NO_ADMIN_AGENTS_FILTERS,
} from "@/sections/agents/AdminAgentsTable";
import type { Agent } from "@/lib/agents/types";
import { toast } from "@opal/layouts";
import useShareableGroups from "@/hooks/useShareableGroups";
import { Permission } from "@/lib/types";

jest.mock("@/lib/permissions/hooks", () => ({
  ...jest.requireActual("@/lib/permissions/hooks"),
  usePermissionAuthority: () => ({
    isGlobalHolder: true,
    isScopedManager: false,
  }),
}));
jest.mock("@/hooks/useShareableUsers", () => ({
  __esModule: true,
  default: () => ({ data: [] }),
}));
jest.mock("@/hooks/useShareableGroups", () => ({
  __esModule: true,
  default: jest.fn(() => ({ data: [{ id: 3, name: "Sales" }] })),
}));
jest.mock("@/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: false }),
}));

const BULK = "/api/admin/agents/bulk";

function agentFixture(id: number, name: string, over: Partial<Agent> = {}) {
  const agent: Agent = {
    id,
    name,
    description: `${name} description`,
    tools: [],
    starter_messages: null,
    document_sets: [],
    is_public: true,
    display_priority: id,
    installation_policy: "AVAILABLE",
    allow_delegation: false,
    builtin_persona: false,
    owner: { id: "owner-1", email: "owner@example.com" },
    owner_group: null,
    user_permission: "OWNER",
    permissions: {
      edit: true,
      share: true,
      delete: true,
      publish: true,
    },
    user_file_ids: [],
    users: [],
    groups: [],
    system_prompt: null,
    replace_base_system_prompt: false,
    task_prompt: null,
    datetime_aware: false,
    ...over,
  };
  return agent;
}

const research = agentFixture(1, "Research");
const support = agentFixture(2, "Support");
const sales = agentFixture(3, "Sales helper", { groups: [3] });

function Table({ agents }: { agents: Agent[] }) {
  const [filters, setFilters] = useState(NO_ADMIN_AGENTS_FILTERS);
  const [query, setQuery] = useState("");
  return (
    <AdminAgentsTable
      agents={agents}
      search={{ value: query, onChange: setQuery, placeholder: "Search" }}
      filters={filters}
      onFiltersChange={setFilters}
      onOpen={jest.fn()}
      emptyState={() => null}
    />
  );
}

async function select(user: ReturnType<typeof setupUser>, names: string[]) {
  for (const name of names)
    await user.click(screen.getByRole("checkbox", { name: `Select ${name}` }));
}

async function openBulkMenu(user: ReturnType<typeof setupUser>) {
  await user.click(screen.getByRole("button", { name: "More actions" }));
}

afterEach(() => jest.restoreAllMocks());

test("Edit sharing offers only the groups the user can share agents with, and sends the chosen availability for the selected agents only", async () => {
  const fetchMock = mockFetch({
    [`POST ${BULK}`]: { succeeded: [1, 3], failed: [] },
  });
  const success = jest.spyOn(toast, "success");
  const user = setupUser();
  render(<Table agents={[research, support, sales]} />);

  await select(user, ["Research", "Sales helper"]);
  expect(screen.getByText("2 selected")).toBeVisible();
  await openBulkMenu(user);
  await user.click(screen.getByRole("menuitem", { name: "Edit sharing" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(
    within(dialog).getByRole("combobox", { name: "Availability" })
  );
  fireEvent.click(screen.getByRole("option", { name: /^Required/ }));
  await user.click(
    within(dialog).getByRole("button", { name: "Apply to 2 agents" })
  );
  expect(jest.mocked(useShareableGroups)).toHaveBeenCalledWith(
    true,
    Permission.MANAGE_AGENTS
  );

  await waitFor(() =>
    expect(requestBody(fetchMock, "POST", BULK)).toEqual({
      action: "share",
      persona_ids: [1, 3],
      sharing: {
        installation_policy: "REQUIRED",
        user_shares: [],
        group_shares: [],
      },
    })
  );
  await waitFor(() => expect(success).toHaveBeenCalledWith("2 agents updated"));
});

test("Delete asks first, lists the agents, then sends the delete", async () => {
  const fetchMock = mockFetch({
    [`POST ${BULK}`]: { succeeded: [1, 2], failed: [] },
  });
  const success = jest.spyOn(toast, "success");
  const user = setupUser();
  render(<Table agents={[research, support, sales]} />);

  await select(user, ["Research", "Support"]);
  await openBulkMenu(user);
  await user.click(screen.getByRole("menuitem", { name: "Delete" }));
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("Delete 2 agents?");
  const list = within(dialog).getByRole("list");
  expect(list).toHaveTextContent("Research");
  expect(list).toHaveTextContent("Support");
  expect(fetchMock).not.toHaveBeenCalled();

  await user.click(within(dialog).getByRole("button", { name: "Delete" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "POST", BULK)).toEqual({
      action: "delete",
      persona_ids: [1, 2],
    })
  );
  await waitFor(() => expect(success).toHaveBeenCalledWith("2 agents deleted"));
});

test("a bulk request that fails as a whole keeps the dialog's edits", async () => {
  mockFetch({
    [`POST ${BULK}`]: new Response(JSON.stringify({ detail: "down" }), {
      status: 500,
    }),
  });
  jest.spyOn(toast, "error");
  const user = setupUser();
  render(<Table agents={[research, support]} />);

  await select(user, ["Research"]);
  await openBulkMenu(user);
  await user.click(screen.getByRole("menuitem", { name: "Edit sharing" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(
    within(dialog).getByRole("combobox", { name: "Availability" })
  );
  fireEvent.click(screen.getByRole("option", { name: /^Required/ }));
  await user.click(
    within(dialog).getByRole("button", { name: "Apply to 1 agent" })
  );

  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(screen.getByRole("dialog")).toBeVisible();
  expect(
    within(screen.getByRole("dialog")).getByRole("combobox", {
      name: "Availability",
    })
  ).toHaveValue("Required");
});

test("a bulk change drops the changed agents' cached details", async () => {
  mockFetch({ [`POST ${BULK}`]: { succeeded: [1], failed: [] } });
  let cache: Map<string, unknown> | undefined;
  function CacheProbe() {
    cache = useSWRConfig().cache as unknown as Map<string, unknown>;
    return null;
  }
  const user = setupUser();
  render(
    <>
      <CacheProbe />
      <Table agents={[research, support]} />
    </>
  );
  cache!.set("/api/persona/1", { data: research });
  cache!.set("/api/persona/2", { data: support });

  await select(user, ["Research"]);
  await openBulkMenu(user);
  await user.click(screen.getByRole("menuitem", { name: "Delete" }));
  const dialog = await screen.findByRole("dialog");
  await user.click(within(dialog).getByRole("button", { name: "Delete" }));

  await waitFor(() =>
    expect(
      (cache!.get("/api/persona/1") as { data?: unknown } | undefined)?.data
    ).toBeUndefined()
  );
  expect(
    (cache!.get("/api/persona/2") as { data?: unknown } | undefined)?.data
  ).toBe(support);
});

test("reports each agent that the server could not change", async () => {
  mockFetch({
    [`POST ${BULK}`]: {
      succeeded: [1],
      failed: [{ persona_id: 2, detail: "Not allowed" }],
    },
  });
  const error = jest.spyOn(toast, "error");
  const user = setupUser();
  render(<Table agents={[research, support, sales]} />);

  await select(user, ["Research", "Support"]);
  await openBulkMenu(user);
  await user.click(screen.getByRole("menuitem", { name: "Edit sharing" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(
    within(dialog).getByRole("combobox", { name: "Availability" })
  );
  fireEvent.click(screen.getByRole("option", { name: /^On by default/ }));
  await user.click(
    within(dialog).getByRole("button", { name: "Apply to 2 agents" })
  );

  expect(
    await screen.findByText("Support: Not allowed", { exact: false })
  ).toBeVisible();
  expect(screen.getByText("1 agent could not be updated")).toBeVisible();
  expect(error).toHaveBeenCalledWith("1 agent could not be updated");
  // The agent that failed stays selected, so a retry acts on it.
  expect(
    screen.getByRole("checkbox", { name: "Select Support" })
  ).toBeChecked();
  expect(
    screen.getByRole("checkbox", { name: "Select Research" })
  ).not.toBeChecked();
});

test("filters by access and by the groups the agents are shared with", async () => {
  const user = setupUser();
  render(
    <Table
      agents={[
        research,
        agentFixture(4, "Private one", { is_public: false }),
        agentFixture(5, "Required one", { installation_policy: "REQUIRED" }),
        sales,
      ]}
    />
  );

  fireEvent.click(screen.getByRole("combobox", { name: "Filter by access" }));
  fireEvent.click(screen.getByRole("option", { name: "Required" }));
  expect(screen.getByRole("row", { name: "Open Required one" })).toBeVisible();
  expect(screen.queryByRole("row", { name: "Open Research" })).toBeNull();

  fireEvent.click(screen.getByRole("combobox", { name: "Filter by access" }));
  fireEvent.click(screen.getByRole("option", { name: "All access" }));
  await user.click(screen.getByRole("combobox", { name: "Filter by group" }));
  fireEvent.click(screen.getByRole("option", { name: "Sales" }));
  expect(screen.getByRole("row", { name: "Open Sales helper" })).toBeVisible();
  expect(screen.queryByRole("row", { name: "Open Private one" })).toBeNull();
});

test("names each agent's audience as the skills admin table does", () => {
  render(
    <Table
      agents={[
        agentFixture(5, "Required one", { installation_policy: "REQUIRED" }),
        agentFixture(6, "Team one", {
          is_public: false,
          users: [{ id: "u2", email: "b@example.com" }],
        }),
        agentFixture(7, "Mine", { is_public: false }),
      ]}
    />
  );

  expect(screen.getByRole("columnheader", { name: "Audience" })).toBeVisible();
  const cell = (name: string) =>
    screen.getByRole("row", { name: `Open ${name}` });
  expect(within(cell("Required one")).getByText("Required")).toBeVisible();
  expect(
    within(cell("Team one")).getByText("Shared with people or groups")
  ).toBeVisible();
  // A private agent names its owner, as a private skill does.
  expect(
    within(cell("Mine")).getAllByText("owner@example.com").length
  ).toBeGreaterThan(1);
  expect(screen.queryByText("Private")).toBeNull();
  expect(screen.queryByText("Organization")).toBeNull();
});
