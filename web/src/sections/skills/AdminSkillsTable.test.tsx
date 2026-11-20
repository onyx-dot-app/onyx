import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import AdminSkillsTable from "@/sections/skills/AdminSkillsTable";
import { customFixture } from "@/lib/skills/__fixtures__/picker";
import type { CustomSkill } from "@/lib/skills/types";

let mockIsMobile = false;
jest.mock("@/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: mockIsMobile }),
}));

afterEach(() => {
  mockIsMobile = false;
});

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

function renderTable(skills: CustomSkill[]) {
  const onShare = jest.fn();
  const onDelete = jest.fn();
  const onOpen = jest.fn();
  render(
    <AdminSkillsTable
      skills={skills}
      bulk={{ selectedIds: new Set(), select: jest.fn(), busy: false }}
      onOpen={onOpen}
      onShare={onShare}
      onDelete={onDelete}
      search={{ value: "", onChange: jest.fn(), placeholder: "Search skills" }}
    />
  );
  return { onShare, onDelete, onOpen };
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

test("the footer shows only the pages, and the bar counts the selection", () => {
  render(
    <AdminSkillsTable
      skills={[published, viewed]}
      bulk={{
        selectedIds: new Set([published.id]),
        select: jest.fn(),
        busy: false,
      }}
      onOpen={jest.fn()}
      onShare={jest.fn()}
      onDelete={jest.fn()}
      search={{ value: "", onChange: jest.fn(), placeholder: "Search skills" }}
    />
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

test("Share and Uninstall call back for an editor, and a viewer gets no Share", async () => {
  const user = setupUser();
  const { onShare, onDelete, onOpen } = renderTable([published, viewed]);

  await user.click(
    screen.getByRole("button", { name: "More for weekly-report" })
  );
  await user.click(screen.getByRole("menuitem", { name: "Share" }));
  expect(onShare).toHaveBeenCalledWith(published);

  await user.click(
    screen.getByRole("button", { name: "More for weekly-report" })
  );
  await user.click(screen.getByRole("menuitem", { name: "Uninstall" }));
  expect(onDelete).toHaveBeenCalledWith(published);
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

test("marks unpublished changes when the live version is older", () => {
  const current = customFixture({
    id: "current",
    name: "lint-rules",
    current_version_number: 2,
    published_version_number: 2,
  });
  renderTable([
    { ...published, installation_policy: "AVAILABLE" },
    current,
    viewed,
  ]);
  expect(
    within(screen.getByRole("row", { name: "Open weekly-report" })).getByText(
      "Unpublished changes"
    )
  ).toBeVisible();
  for (const name of ["lint-rules", "sql-helper"]) {
    expect(
      within(screen.getByRole("row", { name: `Open ${name}` })).queryByText(
        "Unpublished changes"
      )
    ).not.toBeInTheDocument();
  }
});
