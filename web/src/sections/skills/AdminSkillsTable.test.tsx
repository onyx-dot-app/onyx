import { useState, type ComponentProps } from "react";
import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import AdminSkillsTable, {
  NO_ADMIN_SKILLS_FILTERS,
} from "@/sections/skills/AdminSkillsTable";
import {
  ORGANIZATION_LIBRARY,
  builtinFixture,
  customFixture,
  githubMarketplace,
} from "@/lib/skills/__fixtures__/picker";
import type { Skill } from "@/lib/skills/types";

const mockSetBuiltInAvailable = jest.fn();
jest.mock("@/lib/skills/api", () => ({
  ...jest.requireActual("@/lib/skills/api"),
  setBuiltInAvailable: (id: string, available: boolean) =>
    mockSetBuiltInAvailable(id, available),
}));

let mockIsMobile = false;
jest.mock("@/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: mockIsMobile }),
}));

afterEach(() => {
  mockIsMobile = false;
});

/** The table with its filter selections kept as a page keeps them. */
function FilteredTable(
  props: Omit<
    ComponentProps<typeof AdminSkillsTable>,
    "filters" | "onFiltersChange"
  >
) {
  const [filters, setFilters] = useState(NO_ADMIN_SKILLS_FILTERS);
  return (
    <AdminSkillsTable
      {...props}
      filters={filters}
      onFiltersChange={setFilters}
    />
  );
}

const published = customFixture({
  id: "published",
  name: "weekly-report",
  user_permission: "OWNER",
  owner: { id: "me", email: "me@example.com" },
  public_permission: "VIEWER",
  installation_policy: "REQUIRED",
  current_version_number: 3,
  published_version_number: 2,
  group_summaries: [
    {
      group_id: 1,
      group_name: "Sales",
      permission: null,
      installation_policy: "AVAILABLE",
    },
  ],
});
const viewed = customFixture({
  id: "viewed",
  name: "sql-helper",
  user_permission: "VIEWER",
  owner: { id: "other", email: "other@example.com" },
  public_permission: null,
  is_personal: true,
  current_version_number: 1,
  published_version_number: null,
});

function renderTable(skills: Skill[]) {
  const onShare = jest.fn();
  const onOpen = jest.fn();
  render(
    <FilteredTable
      skills={skills}
      search={{ value: "", onChange: jest.fn(), placeholder: "Search skills" }}
      enablement={{ isPending: () => false, enabledOf: () => true }}
      noun="skill"
      onOpen={onOpen}
      onShare={onShare}
      emptyState={() => null}
    />
  );
  return { onShare, onOpen };
}

test("shows the audience of each skill, with no groups, source column or switch", () => {
  renderTable([published, viewed]);
  const row = screen.getByRole("row", { name: "Open weekly-report" });
  expect(within(row).getAllByText("Required", { exact: true })).toHaveLength(2);
  // Group access shows only on the skill's own page.
  expect(within(row).queryByText(/Sales/)).toBeNull();
  expect(within(row).queryByText("Organization library")).toBeNull();
  expect(within(row).queryByRole("switch")).toBeNull();
  // The version column is hidden until an admin shows it.
  expect(within(row).queryByText("v3 · v2 live")).toBeNull();

  const other = screen.getByRole("row", { name: "Open sql-helper" });
  // An owner-only skill names its owner.
  expect(within(other).getByText("other@example.com")).toBeVisible();
  expect(within(other).queryByText("Only the owner")).toBeNull();
});

test("the footer shows only the pages, and the bar counts the selection", async () => {
  renderTable([published, viewed]);
  await setupUser().click(
    screen.getByRole("checkbox", { name: "Select weekly-report" })
  );
  expect(
    screen.getByRole("searchbox", { name: "Search skills" })
  ).toBeInTheDocument();
  expect(screen.getByText("1 selected")).toBeInTheDocument();
  expect(screen.queryByText(/items? selected/)).not.toBeInTheDocument();
  expect(
    screen.queryByText("Select items to continue")
  ).not.toBeInTheDocument();
});

test("Share calls back and Uninstall asks first for an editor, and a viewer gets no Share", async () => {
  const user = setupUser();
  const { onShare, onOpen } = renderTable([published, viewed]);

  await user.click(
    screen.getByRole("button", { name: "More for weekly-report" })
  );
  await user.click(screen.getByRole("menuitem", { name: "Share" }));
  expect(onShare).toHaveBeenCalledWith(published);

  await user.click(
    screen.getByRole("button", { name: "More for weekly-report" })
  );
  await user.click(screen.getByRole("menuitem", { name: "Uninstall" }));
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByText("weekly-report")).toBeInTheDocument();
  await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(onOpen).not.toHaveBeenCalled();

  await user.click(screen.getByRole("button", { name: "More for sql-helper" }));
  expect(
    screen.queryByRole("menuitem", { name: "Share" })
  ).not.toBeInTheDocument();
});

test("an owner gets no Share for a plugin of a personal marketplace", async () => {
  const user = setupUser();
  const personal = customFixture({
    id: "personal",
    name: "my-kit",
    user_permission: "OWNER",
    owner: { id: "me", email: "me@example.com" },
    marketplace: {
      id: "m-personal",
      name: "me/plugins",
      kind: "github",
      repository: "me/plugins",
      personal: true,
    },
  });
  renderTable([personal]);

  await user.click(screen.getByRole("button", { name: "More for my-kit" }));
  expect(
    screen.queryByRole("menuitem", { name: "Share" })
  ).not.toBeInTheDocument();
});

test("at phone width a row shows only the name and menu", () => {
  mockIsMobile = true;
  renderTable([published]);
  const row = screen.getByRole("row", { name: "Open weekly-report" });
  expect(within(row).getByText("weekly-report")).toBeVisible();
  expect(
    within(row).getByRole("button", { name: "More for weekly-report" })
  ).toBeInTheDocument();
  expect(within(row).queryByText("Groups: Sales: Available")).toBeNull();
});

test("the group filter offers the groups of the chosen source", async () => {
  const user = setupUser();
  const library = customFixture({
    id: "library",
    name: "library-skill",
    marketplace: ORGANIZATION_LIBRARY,
    group_summaries: [
      {
        group_id: 1,
        group_name: "Sales",
        permission: null,
        installation_policy: null,
      },
    ],
  });
  const upload = customFixture({
    id: "upload",
    name: "upload-skill",
    group_summaries: [
      {
        group_id: 2,
        group_name: "Ops",
        permission: null,
        installation_policy: null,
      },
    ],
  });
  renderTable([library, upload]);

  await user.click(
    screen.getByRole("combobox", { name: "Filter by marketplace" })
  );
  await user.click(screen.getByRole("option", { name: "Users' uploads" }));
  expect(
    screen.queryByRole("row", { name: "Open library-skill" })
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("combobox", { name: "Filter by group" }));
  expect(
    screen.getAllByRole("option").map((option) => option.textContent)
  ).toEqual(["All groups", "Ops"]);
});

test("the marketplace and group filters sit side by side in their own boxes, after the search", () => {
  const summary = (group_id: number, group_name: string) => ({
    group_id,
    group_name,
    permission: null,
    installation_policy: null,
  });
  renderTable([
    customFixture({
      id: "library",
      name: "library-skill",
      marketplace: ORGANIZATION_LIBRARY,
      group_summaries: [summary(1, "Sales")],
    }),
    customFixture({
      id: "upload",
      name: "upload-skill",
      group_summaries: [summary(2, "Ops")],
    }),
  ]);

  const search = screen.getByRole("searchbox", { name: "Search skills" });
  const source = screen.getByRole("combobox", {
    name: "Filter by marketplace",
  });
  const group = screen.getByRole("combobox", { name: "Filter by group" });
  let bar = search.parentElement;
  while (bar && !(bar.contains(source) && bar.contains(group)))
    bar = bar.parentElement;
  const boxes = Array.from(bar?.children ?? []);
  const indexOf = (element: HTMLElement) =>
    boxes.findIndex((box) => box.contains(element));
  // The search, then each filter in its own box of the same row.
  expect(indexOf(search)).toBe(0);
  expect(indexOf(source)).toBe(1);
  expect(indexOf(group)).toBe(2);
});

test("the marketplace filter lists the library, the uploads, then each marketplace by its shown title", async () => {
  const user = setupUser();
  const personal = customFixture({
    id: "personal",
    name: "personal-skill",
    marketplace: githubMarketplace({ id: "m-personal", personal: true }),
  });
  const company = customFixture({
    id: "company",
    name: "company-skill",
    marketplace: githubMarketplace(),
  });
  const library = customFixture({
    id: "library",
    name: "library-skill",
    marketplace: ORGANIZATION_LIBRARY,
  });
  const upload = customFixture({ id: "upload", name: "upload-skill" });
  renderTable([personal, upload, company, library]);

  await user.click(
    screen.getByRole("combobox", { name: "Filter by marketplace" })
  );
  expect(
    screen.getAllByRole("option").map((option) => option.textContent)
  ).toEqual([
    "All marketplaces",
    "Organization library",
    "Users' uploads",
    "acme/plugins",
    "acme/plugins (personal)",
  ]);
  await user.click(
    screen.getByRole("option", { name: "acme/plugins (personal)" })
  );
  expect(
    screen.getByRole("row", { name: "Open personal-skill" })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("row", { name: "Open company-skill" })
  ).not.toBeInTheDocument();
});

test("the marketplace filter groups the organization's marketplaces and Onyx's built-ins", async () => {
  const user = setupUser();
  const library = customFixture({
    id: "library",
    name: "library-skill",
    marketplace: ORGANIZATION_LIBRARY,
  });
  const upload = customFixture({ id: "upload", name: "upload-skill" });
  const builtIn = builtinFixture({ name: "deep-research", kind: "plugin" });
  renderTable([builtIn, upload, library]);

  const filter = () =>
    screen.getByRole("combobox", { name: "Filter by marketplace" });
  await user.click(filter());
  expect(screen.getByText("From your organization")).toBeVisible();
  expect(screen.getByText("From Onyx")).toBeVisible();
  expect(
    screen.getAllByRole("option").map((option) => option.textContent)
  ).toEqual([
    "All marketplaces",
    "All from your organization",
    "Organization library",
    "Users' uploads",
    "Onyx",
  ]);

  await user.click(
    screen.getByRole("option", { name: "All from your organization" })
  );
  expect(
    screen.getByRole("row", { name: "Open library-skill" })
  ).toBeInTheDocument();
  expect(
    screen.getByRole("row", { name: "Open upload-skill" })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("row", { name: "Open deep-research" })
  ).not.toBeInTheDocument();

  await user.click(filter());
  await user.click(screen.getByRole("option", { name: "Onyx" }));
  expect(
    screen.getByRole("row", { name: "Open deep-research" })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("row", { name: "Open library-skill" })
  ).not.toBeInTheDocument();
});

test("a picked source that empties is dropped, and does not come back with its items", async () => {
  const user = setupUser();
  const company = customFixture({
    id: "company",
    name: "company-skill",
    marketplace: githubMarketplace(),
  });
  const upload = customFixture({ id: "upload", name: "upload-skill" });
  function Table({ skills }: { skills: Skill[] }) {
    return (
      <FilteredTable
        skills={skills}
        search={{ value: "", onChange: jest.fn(), placeholder: "Search" }}
        enablement={{ isPending: () => false, enabledOf: () => true }}
        noun="skill"
        onOpen={jest.fn()}
        onShare={jest.fn()}
        emptyState={() => null}
      />
    );
  }
  const { rerender } = render(<Table skills={[company, upload]} />);
  await user.click(
    screen.getByRole("combobox", { name: "Filter by marketplace" })
  );
  await user.click(screen.getByRole("option", { name: "acme/plugins" }));
  expect(
    screen.queryByRole("row", { name: "Open upload-skill" })
  ).not.toBeInTheDocument();

  rerender(<Table skills={[upload]} />);
  rerender(<Table skills={[company, upload]} />);

  expect(
    screen.getByRole("row", { name: "Open upload-skill" })
  ).toBeInTheDocument();
  expect(
    screen.getByRole("row", { name: "Open company-skill" })
  ).toBeInTheDocument();
});

test("the search matches a row's source as the source filter names it, and its audience", async () => {
  const user = setupUser();
  const company = customFixture({
    id: "company",
    name: "company-skill",
    marketplace: githubMarketplace(),
    public_permission: "VIEWER",
    published_version_number: 1,
  });
  const library = customFixture({
    id: "library",
    name: "library-skill",
    marketplace: ORGANIZATION_LIBRARY,
    public_permission: "VIEWER",
    published_version_number: 1,
  });
  function Searchable() {
    const [query, setQuery] = useState("");
    return (
      <FilteredTable
        skills={[company, library, published]}
        search={{
          value: query,
          onChange: setQuery,
          placeholder: "Search skills",
        }}
        enablement={{ isPending: () => false, enabledOf: () => true }}
        noun="skill"
        onOpen={jest.fn()}
        onShare={jest.fn()}
        emptyState={() => null}
      />
    );
  }
  render(<Searchable />);
  const search = screen.getByRole("searchbox", { name: "Search skills" });
  const shown = () =>
    screen
      .queryAllByRole("row", { name: /^Open / })
      .map((row) => row.getAttribute("aria-label"));

  await user.type(search, "organization library");
  expect(shown()).toEqual(["Open library-skill"]);

  await user.clear(search);
  await user.type(search, "acme/plugins");
  expect(shown()).toEqual(["Open company-skill"]);

  await user.clear(search);
  await user.type(search, "required");
  expect(shown()).toEqual(["Open weekly-report"]);
});

test("the search matches each word anywhere in a row's search text", async () => {
  const user = setupUser();
  function Searchable() {
    const [query, setQuery] = useState("");
    return (
      <FilteredTable
        skills={[published, viewed]}
        search={{
          value: query,
          onChange: setQuery,
          placeholder: "Search skills",
        }}
        enablement={{ isPending: () => false, enabledOf: () => true }}
        noun="skill"
        onOpen={jest.fn()}
        onShare={jest.fn()}
        emptyState={() => null}
      />
    );
  }
  render(<Searchable />);

  await user.type(
    screen.getByRole("searchbox", { name: "Search skills" }),
    "report me@"
  );
  expect(
    screen.getByRole("row", { name: "Open weekly-report" })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("row", { name: "Open sql-helper" })
  ).not.toBeInTheDocument();
});

test("a built-in's menu turns it off, and on again while it is off", async () => {
  const user = setupUser();
  mockSetBuiltInAvailable.mockResolvedValue(undefined);
  // The settings load again, since deep research follows one of them.
  const fetchSpy = jest
    .spyOn(global, "fetch")
    .mockImplementation(async () => new Response("{}", { status: 200 }));
  const on = builtinFixture({ id: "on", name: "deep-research" });
  const off = builtinFixture({
    id: "off",
    name: "pptx",
    is_available: false,
  });
  renderTable([on, off]);

  await user.click(
    screen.getByRole("button", { name: "More for deep-research" })
  );
  expect(
    screen.queryByRole("menuitem", { name: "Turn on" })
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("menuitem", { name: "Turn off" }));
  expect(mockSetBuiltInAvailable).toHaveBeenCalledWith("on", false);

  await user.click(screen.getByRole("button", { name: "More for pptx" }));
  await user.click(screen.getByRole("menuitem", { name: "Turn on" }));
  expect(mockSetBuiltInAvailable).toHaveBeenCalledWith("off", true);
  fetchSpy.mockRestore();
});

test("a built-in plugin's row has no Share and cannot be selected or uninstalled", async () => {
  const user = setupUser();
  renderTable([
    builtinFixture({
      name: "deep-research",
      kind: "plugin",
      can_delete: false,
    }),
  ]);

  expect(screen.getByText("Required")).toBeInTheDocument();
  expect(
    screen.getByRole("checkbox", { name: "Select deep-research" })
  ).toHaveAttribute("aria-disabled", "true");
  await user.click(
    screen.getByRole("button", { name: "More for deep-research" })
  );
  expect(
    screen.queryByRole("menuitem", { name: "Share" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", { name: "Uninstall" })
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("menuitem", { name: "View details" })
  ).toBeInTheDocument();
});
