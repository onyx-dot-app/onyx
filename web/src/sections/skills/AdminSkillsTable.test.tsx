import { useState, type ComponentProps } from "react";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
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

let mockIsManager = false;
jest.mock("@/lib/permissions/hooks", () => ({
  ...jest.requireActual("@/lib/permissions/hooks"),
  usePermissionAuthority: () => ({
    isGlobalHolder: mockIsManager,
    isScopedManager: false,
  }),
}));

const mockUpdatePluginShares = jest.fn();
const mockBulkUpdateSkills = jest.fn();
jest.mock("@/lib/skills/api", () => ({
  ...jest.requireActual("@/lib/skills/api"),
  updatePluginShares: (...args: unknown[]) => mockUpdatePluginShares(...args),
  bulkUpdateSkills: (...args: unknown[]) => mockBulkUpdateSkills(...args),
}));

const mockCopyText = jest.fn();
jest.mock("@opal/utils", () => ({
  ...jest.requireActual("@opal/utils"),
  copyText: (...args: unknown[]) => mockCopyText(...args),
}));

let mockIsMobile = false;
jest.mock("@/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: mockIsMobile }),
}));

afterEach(() => {
  mockIsMobile = false;
  mockIsManager = false;
  mockUpdatePluginShares.mockReset();
  mockBulkUpdateSkills.mockReset();
  mockCopyText.mockReset();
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

function renderTable(
  skills: Skill[],
  over: Partial<ComponentProps<typeof FilteredTable>> = {}
) {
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
      {...over}
    />
  );
  return { onShare, onOpen };
}

test("shows the audience, marketplace and version of each skill, with no groups or switch", () => {
  renderTable([published, viewed]);
  const row = screen.getByRole("row", { name: "Open weekly-report" });
  // Audience says Required; the name has no Required badge.
  expect(within(row).getAllByText("Required", { exact: true })).toHaveLength(1);
  expect(within(row).getByText(published.description)).toBeVisible();
  // Group access shows only on the skill's own page.
  expect(within(row).queryByText(/Sales/)).toBeNull();
  expect(within(row).getByText("Made by members")).toBeVisible();
  expect(within(row).queryByRole("switch")).toBeNull();
  // Only the live version: the Versions tab has the newer ones.
  expect(within(row).getByText("v2")).toBeVisible();
  expect(within(row).queryByText(/v3/)).not.toBeInTheDocument();

  const other = screen.getByRole("row", { name: "Open sql-helper" });
  // An owner-only skill names its owner.
  expect(within(other).getByText("other@example.com")).toBeVisible();
  expect(within(other).queryByText("Only the owner")).toBeNull();
});

test("a skill with errors says Has errors, as the other pages do", async () => {
  const broken = customFixture({
    id: "broken",
    name: "broken",
    is_valid: false,
  });
  renderTable([broken]);
  const row = screen.getByRole("row", { name: "Open broken" });
  const badge = within(row).getByText("Has errors");
  await setupUser().hover(badge);
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "This skill's current version has errors"
  );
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

test("Share calls back and Delete asks first, naming the skill, for an editor, and a viewer gets no Share", async () => {
  const user = setupUser();
  const { onShare, onOpen } = renderTable([published, viewed]);

  await user.click(
    screen.getByRole("button", { name: "More actions for weekly-report" })
  );
  await user.click(screen.getByRole("menuitem", { name: "Share" }));
  expect(onShare).toHaveBeenCalledWith(published);

  await user.click(
    screen.getByRole("button", { name: "More actions for weekly-report" })
  );
  await user.click(screen.getByRole("menuitem", { name: "Delete" }));
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByText("weekly-report")).toBeInTheDocument();
  await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(onOpen).not.toHaveBeenCalled();

  await user.click(
    screen.getByRole("button", { name: "More actions for sql-helper" })
  );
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

  await user.click(
    screen.getByRole("button", { name: "More actions for my-kit" })
  );
  expect(
    screen.queryByRole("menuitem", { name: "Share" })
  ).not.toBeInTheDocument();
});

test("at phone width a row shows the name, its audience in place of the description, and the menu", () => {
  mockIsMobile = true;
  renderTable([published]);
  const row = screen.getByRole("row", { name: "Open weekly-report" });
  expect(within(row).getByText("weekly-report")).toBeVisible();
  expect(within(row).getByText("Required", { exact: true })).toBeVisible();
  expect(within(row).queryByText(published.description)).toBeNull();
  expect(
    within(row).getByRole("button", { name: "More actions for weekly-report" })
  ).toBeInTheDocument();
  expect(within(row).queryByText("Groups: Sales: Available")).toBeNull();
  expect(within(row).queryByText("Made by members")).toBeNull();
  expect(within(row).queryByText("v3 · v2 live")).toBeNull();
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
  await user.click(screen.getByRole("option", { name: /^Made by members/ }));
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
    "Organization librarySkills and plugins published to the organization.",
    "Made by membersPrivate skills and plugins that members made or uploaded.",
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
    "All",
    "Organization librarySkills and plugins published to the organization.",
    "Made by membersPrivate skills and plugins that members made or uploaded.",
    "Onyx librarySkills and plugins that Onyx provides.",
  ]);

  await user.click(screen.getByRole("option", { name: "All" }));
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
  await user.click(screen.getByRole("option", { name: /^Onyx library/ }));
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

test("a built-in plugin's row has no Share and cannot be selected or deleted", async () => {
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
    screen.getByRole("button", { name: "More actions for deep-research" })
  );
  expect(
    screen.queryByRole("menuitem", { name: "Share" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", { name: "Delete" })
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("menuitem", { name: "View details" })
  ).toBeInTheDocument();
});

test("a row's menu opens the upload of a new version and the versions, and copies the member link", async () => {
  const user = setupUser();
  const onUploadVersion = jest.fn();
  const onOpenVersions = jest.fn();
  mockCopyText.mockResolvedValue(undefined);
  render(
    <FilteredTable
      skills={[published]}
      search={{ value: "", onChange: jest.fn(), placeholder: "Search" }}
      enablement={{ isPending: () => false, enabledOf: () => true }}
      noun="plugin"
      onOpen={jest.fn()}
      onShare={jest.fn()}
      onUploadVersion={onUploadVersion}
      onOpenVersions={onOpenVersions}
      emptyState={() => null}
    />
  );
  const openMenu = () =>
    user.click(
      screen.getByRole("button", { name: "More actions for weekly-report" })
    );

  await openMenu();
  await user.click(
    screen.getByRole("menuitem", { name: "Upload new version" })
  );
  expect(onUploadVersion).toHaveBeenCalledWith(published);

  await openMenu();
  await user.click(screen.getByRole("menuitem", { name: "Version history" }));
  expect(onOpenVersions).toHaveBeenCalledWith(published);

  await openMenu();
  await user.click(
    screen.getByRole("menuitem", { name: "Copy link for members" })
  );
  expect(mockCopyText).toHaveBeenCalledWith(
    "http://localhost/app/customize/plugins/published"
  );
});

test("a row the user only views offers no upload, versions or installation", async () => {
  const user = setupUser();
  render(
    <FilteredTable
      skills={[viewed]}
      search={{ value: "", onChange: jest.fn(), placeholder: "Search" }}
      enablement={{ isPending: () => false, enabledOf: () => true }}
      noun="plugin"
      onOpen={jest.fn()}
      onShare={jest.fn()}
      onUploadVersion={jest.fn()}
      onOpenVersions={jest.fn()}
      emptyState={() => null}
    />
  );

  await user.click(
    screen.getByRole("button", { name: "More actions for sql-helper" })
  );
  expect(
    screen.getByRole("menuitem", { name: "View details" })
  ).toBeInTheDocument();
  for (const name of ["Upload new version", "Version history"])
    expect(screen.queryByRole("menuitem", { name })).not.toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", { name: /^Installation/ })
  ).not.toBeInTheDocument();
});

test("a plugin manager sets a row's installation from its menu", async () => {
  const user = setupUser();
  mockIsManager = true;
  mockUpdatePluginShares.mockResolvedValue(published);
  renderTable([published]);

  await user.click(
    screen.getByRole("button", { name: "More actions for weekly-report" })
  );
  await user.click(screen.getByRole("menuitem", { name: /^Installation/ }));
  await user.click(screen.getByRole("menuitem", { name: /^Available/ }));

  expect(mockUpdatePluginShares).toHaveBeenCalledWith("published", {
    installation_policy: "AVAILABLE",
  });
});

const ownedPrivate = customFixture({
  id: "owned-private",
  name: "release-notes",
  user_permission: "OWNER",
  owner: { id: "me", email: "me@example.com" },
  public_permission: null,
  installation_policy: "REQUIRED",
});

test("a plugin manager sets the installation of every selected row at once", async () => {
  const user = setupUser();
  mockIsManager = true;
  mockBulkUpdateSkills.mockResolvedValue({
    succeeded: ["published", "owned-private"],
    failed: [],
  });
  renderTable([published, ownedPrivate]);

  await user.click(
    screen.getByRole("checkbox", { name: "Select weekly-report" })
  );
  await user.click(
    screen.getByRole("checkbox", { name: "Select release-notes" })
  );
  await user.click(screen.getByRole("button", { name: "More actions" }));
  // Both rows are Required, so the item shows it.
  await user.click(
    screen.getByRole("menuitem", { name: /^Installation.*Required/ })
  );
  await user.click(screen.getByRole("menuitem", { name: /^Available/ }));

  expect(mockBulkUpdateSkills).toHaveBeenCalledWith({
    action: "share",
    skill_ids: ["published", "owned-private"],
    sharing: { installation_policy: "AVAILABLE" },
  });
});

test("the bulk installation item shows no level when the selected rows differ", async () => {
  const user = setupUser();
  mockIsManager = true;
  renderTable([published, { ...ownedPrivate, installation_policy: null }]);

  await user.click(
    screen.getByRole("checkbox", { name: "Select weekly-report" })
  );
  await user.click(
    screen.getByRole("checkbox", { name: "Select release-notes" })
  );
  await user.click(screen.getByRole("button", { name: "More actions" }));
  expect(
    screen.getByRole("menuitem", { name: /^Installation/ })
  ).not.toHaveTextContent("Required");
});

test("a member who is no plugin manager gets no installation in the bulk menu", async () => {
  const user = setupUser();
  renderTable([published]);

  await user.click(
    screen.getByRole("checkbox", { name: "Select weekly-report" })
  );
  await user.click(screen.getByRole("button", { name: "More actions" }));
  expect(
    screen.getByRole("menuitem", { name: /^Edit sharing/ })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", { name: /^Installation/ })
  ).not.toBeInTheDocument();
});

test("a member who is no plugin manager gets no installation in the menu", async () => {
  const user = setupUser();
  renderTable([published]);

  await user.click(
    screen.getByRole("button", { name: "More actions for weekly-report" })
  );
  expect(
    screen.queryByRole("menuitem", { name: /^Installation/ })
  ).not.toBeInTheDocument();
});

test("the audience filter keeps the rows that reach that audience", async () => {
  const user = setupUser();
  renderTable([published, viewed]);

  await user.click(
    screen.getByRole("combobox", { name: "Filter by audience" })
  );
  await user.click(screen.getByRole("option", { name: "Only the owner" }));

  expect(screen.getByRole("row", { name: "Open sql-helper" })).toBeVisible();
  expect(
    screen.queryByRole("row", { name: "Open weekly-report" })
  ).not.toBeInTheDocument();

  await user.click(
    screen.getByRole("combobox", { name: "Filter by audience" })
  );
  await user.click(screen.getByRole("option", { name: "Everyone" }));
  expect(screen.getByRole("row", { name: "Open weekly-report" })).toBeVisible();
  expect(
    screen.queryByRole("row", { name: "Open sql-helper" })
  ).not.toBeInTheDocument();
});

test("the level a row already has saves nothing", async () => {
  const user = setupUser();
  mockIsManager = true;
  renderTable([published]);

  await user.click(
    screen.getByRole("button", { name: "More actions for weekly-report" })
  );
  await user.click(screen.getByRole("menuitem", { name: /^Installation/ }));
  await user.click(screen.getByRole("menuitem", { name: /^Required/ }));

  expect(mockUpdatePluginShares).not.toHaveBeenCalled();
});

test("a plugin of a personal marketplace offers no installation, and a synced plugin no upload", async () => {
  const user = setupUser();
  mockIsManager = true;
  const synced = customFixture({
    id: "synced",
    name: "synced-kit",
    kind: "plugin",
    user_permission: "EDITOR",
    content_locked: true,
    marketplace: githubMarketplace({ id: "m-personal", personal: true }),
  });
  render(
    <FilteredTable
      skills={[synced]}
      search={{ value: "", onChange: jest.fn(), placeholder: "Search" }}
      enablement={{ isPending: () => false, enabledOf: () => true }}
      noun="plugin"
      onOpen={jest.fn()}
      onShare={jest.fn()}
      onUploadVersion={jest.fn()}
      onOpenVersions={jest.fn()}
      emptyState={() => null}
    />
  );

  await user.click(
    screen.getByRole("button", { name: "More actions for synced-kit" })
  );
  expect(
    screen.getByRole("menuitem", { name: "Version history" })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", { name: "Upload new version" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", { name: /^Installation/ })
  ).not.toBeInTheDocument();
});

test("a row that is one skill of a plugin only opens", async () => {
  const user = setupUser();
  mockIsManager = true;
  render(
    <FilteredTable
      skills={[published]}
      search={{ value: "", onChange: jest.fn(), placeholder: "Search" }}
      enablement={{ isPending: () => false, enabledOf: () => true }}
      noun="skill"
      onOpen={jest.fn()}
      onShare={jest.fn()}
      pluginOf={() => "agent-teams"}
      emptyState={() => null}
    />
  );

  await user.click(
    screen.getByRole("button", { name: "More actions for weekly-report" })
  );
  expect(
    screen.getAllByRole("menuitem").map((item) => item.textContent)
  ).toEqual(["View details"]);
});

test("the Skills table has no Capabilities column", () => {
  renderTable([published]);
  expect(
    screen.queryByRole("columnheader", { name: "Capabilities" })
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("columnheader", { name: "Marketplace" })
  ).toBeInTheDocument();
});

test("with the user counts, the table has a Users column that sorts", async () => {
  const user = setupUser();
  const quiet = customFixture({
    id: "quiet",
    name: "quiet-kit",
    kind: "plugin",
  });
  const busy = customFixture({ id: "busy", name: "busy-kit", kind: "plugin" });
  const builtIn = builtinFixture({
    id: "research",
    name: "research",
    kind: "plugin",
  });
  renderTable([quiet, busy, builtIn], {
    noun: "plugin",
    userCounts: new Map([["busy", 12]]),
  });
  const users = (name: string) =>
    within(screen.getByRole("row", { name: `Open ${name}` })).getAllByRole(
      "cell"
    )[5]?.textContent;

  expect(
    screen.getByRole("columnheader", { name: /Users \(30d\)/ })
  ).toBeVisible();
  expect(users("busy-kit")).toBe("12");
  expect(users("quiet-kit")).toBe("0");
  // A built-in has no usage record.
  expect(users("research")).toBe("—");

  const header = screen.getByRole("columnheader", { name: /Users \(30d\)/ });
  const first = () => screen.getAllByRole("row").slice(1)[0];
  // A number column sorts from the most first, then from the least.
  await user.click(within(header).getByRole("button"));
  expect(first()).toHaveAccessibleName("Open busy-kit");
  await user.click(within(header).getByRole("button"));
  expect(first()).not.toHaveAccessibleName("Open busy-kit");
});

test("without the user counts, the table has no Users column", () => {
  renderTable([published], { noun: "plugin" });

  expect(
    screen.queryByRole("columnheader", { name: /Users/ })
  ).not.toBeInTheDocument();
});

test("a row takes no second installation choice while the first one saves", async () => {
  const user = setupUser();
  mockIsManager = true;
  let finish: (skill: Skill) => void = () => {};
  mockUpdatePluginShares.mockReturnValue(
    new Promise<Skill>((resolve) => {
      finish = resolve;
    })
  );
  renderTable([published]);
  const openMenu = () =>
    user.click(
      screen.getByRole("button", { name: "More actions for weekly-report" })
    );

  await openMenu();
  await user.click(screen.getByRole("menuitem", { name: /^Installation/ }));
  await user.click(screen.getByRole("menuitem", { name: /^Available/ }));

  await openMenu();
  const installation = () =>
    screen.getByRole("menuitem", { name: /^Installation/ });
  expect(installation()).toHaveAttribute("aria-disabled", "true");

  // The table keeps a row's open menu while the save and the reload end.
  finish(published);
  await waitFor(() =>
    expect(installation()).not.toHaveAttribute("aria-disabled", "true")
  );
});
