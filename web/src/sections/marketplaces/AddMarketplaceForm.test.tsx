import { SeedContext } from "@/lib/dev/hooks";
import { skills } from "@/lib/dev/catalogExamples";
import { useMarketplaceExamples } from "@/lib/marketplaces/useMarketplaceExamples";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import { AddMarketplaceForm } from "@/sections/marketplaces/AddMarketplaceForm";

const page = { trail: [] };
import {
  detailFixture,
  previewFixture,
} from "@/sections/marketplaces/__fixtures__/marketplace";
import type { MarketplacePreviewEntry } from "@/lib/marketplaces/types";

let mockIsManager = false;
let mockPathname = "/app/customize/plugins";
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => mockPathname,
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockIsManager,
    isScopedManager: false,
  }),
}));

afterEach(() => {
  mockIsManager = false;
  mockPathname = "/app/customize/plugins";
  jest.restoreAllMocks();
});

async function resolveSource() {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  await user.type(screen.getByLabelText("Repository"), "acme/plugins");
  await user.click(screen.getByRole("button", { name: "Expand Advanced" }));
  await user.type(screen.getByLabelText("Folder"), "catalog");
  await user.type(screen.getByLabelText("Branch, Tag or Commit"), "main");
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByText("Confirm Marketplace");
  return user;
}

test("shows the resolved source and the plugins before it adds a personal marketplace", async () => {
  const fetchMock = mockFetch({
    "POST /api/marketplaces/preview": previewFixture(),
    "POST /api/marketplaces": detailFixture(),
  });
  const onAdded = jest.fn();
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={onAdded} page={page} />
  );

  const user = await resolveSource();

  expect(requestBody(fetchMock, "POST", "/api/marketplaces/preview")).toEqual({
    repository: "acme/plugins",
    folder: "catalog",
    ref: "main",
  });
  expect(screen.getByText("acme/plugins")).toBeInTheDocument();
  expect(screen.getByText("catalog")).toBeInTheDocument();
  expect(screen.getByText("b".repeat(12))).toBeInTheDocument();
  expect(screen.getByText("acme-plugins: 1 plugin to add")).toBeInTheDocument();
  const plugins = screen.getByRole("table", { name: "Plugins" });
  expect(within(plugins).getByText("review-kit")).toBeInTheDocument();
  expect(
    within(plugins).getByText("2 skills · 1 integration")
  ).toBeInTheDocument();
  expect(within(plugins).getByText("Will install")).toBeInTheDocument();
  expect(screen.queryByText("Cannot install")).not.toBeInTheDocument();
  const filter = screen.getByRole("combobox", { name: "Filter by status" });
  expect(filter).toHaveValue("Will install (1)");
  await user.click(filter);
  await user.click(
    await screen.findByRole("option", { name: "Cannot use (1)" })
  );
  expect(screen.getByText("The plugin has no skills.")).toBeInTheDocument();
  expect(screen.getByText("Cannot install")).toBeInTheDocument();
  expect(screen.queryByText("Marketplace Type")).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Add marketplace" }));

  expect(requestBody(fetchMock, "POST", "/api/marketplaces")).toEqual({
    repository: "acme/plugins",
    folder: "catalog",
    ref: "main",
    scope: "personal",
    name: "acme-plugins",
    default_installation_policy: null,
  });
  expect(onAdded).toHaveBeenCalledWith(detailFixture());
});

test("a plugin manager adds a company marketplace with a default access", async () => {
  mockIsManager = true;
  const fetchMock = mockFetch({
    "POST /api/marketplaces/preview": previewFixture(),
    "POST /api/marketplaces": detailFixture({ scope: "company" }),
  });
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={jest.fn()} page={page} />
  );
  const user = await resolveSource();

  // Outside the admin panel a manager starts at Personal, as a member does.
  expect(
    screen.getByRole("combobox", { name: "Marketplace Type" })
  ).toHaveValue("Personal");
  await user.click(screen.getByRole("combobox", { name: "Marketplace Type" }));
  await user.click(screen.getByRole("option", { name: /Company/ }));
  await user.click(screen.getByRole("combobox", { name: "Default Access" }));
  await user.click(screen.getByRole("option", { name: /Not available/ }));
  await user.click(screen.getByRole("button", { name: "Add marketplace" }));

  expect(requestBody(fetchMock, "POST", "/api/marketplaces")).toMatchObject({
    scope: "company",
    default_installation_policy: "NOT_AVAILABLE",
  });
});

test("in the admin panel a plugin manager starts at Company", async () => {
  mockIsManager = true;
  mockPathname = "/admin/plugins";
  const fetchMock = mockFetch({
    "POST /api/marketplaces/preview": previewFixture(),
    "POST /api/marketplaces": detailFixture({ scope: "company" }),
  });
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={jest.fn()} page={page} />
  );
  const user = await resolveSource();

  expect(
    screen.getByRole("combobox", { name: "Marketplace Type" })
  ).toHaveValue("Company");
  await user.click(screen.getByRole("button", { name: "Add marketplace" }));

  expect(requestBody(fetchMock, "POST", "/api/marketplaces")).toMatchObject({
    scope: "company",
    default_installation_policy: "AVAILABLE",
  });
});

test("a failed read shows its reason and cannot be added", async () => {
  mockFetch({
    "POST /api/marketplaces/preview": previewFixture({
      status: "failed",
      name: null,
      reason: "No .claude-plugin/marketplace.json in catalog.",
      entries: [],
    }),
  });
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={jest.fn()} page={page} />
  );
  const user = await resolveSource();

  const alert = screen.getByText("Onyx cannot read this marketplace");
  expect(alert).toBeInTheDocument();
  expect(
    screen.getByText("No .claude-plugin/marketplace.json in catalog.")
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Add marketplace" })
  ).toBeDisabled();

  await user.click(screen.getByRole("button", { name: "Back" }));
  expect(screen.getByLabelText("Repository")).toHaveValue("acme/plugins");
});

test("a GitHub error shows the server message", async () => {
  mockFetch({
    "POST /api/marketplaces/preview": () =>
      new Response(JSON.stringify({ detail: "Repository not found." }), {
        status: 404,
      }),
  });
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={jest.fn()} page={page} />
  );
  const user = setupUser();
  await user.type(screen.getByLabelText("Repository"), "acme/missing");
  await user.click(screen.getByRole("button", { name: "Continue" }));

  expect(
    within(await screen.findByRole("alert")).getByText("Repository not found.")
  ).toBeInTheDocument();
});

test("a marketplace that is already added says so and cannot be added again", async () => {
  mockFetch({
    "POST /api/marketplaces/preview": previewFixture({ added_personal: true }),
  });
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={jest.fn()} page={page} />
  );
  await resolveSource();

  expect(
    screen.getByText("You already added this marketplace.")
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Add marketplace" })
  ).toBeDisabled();
});

test("GitHub's rate limit says when it resets", async () => {
  mockFetch({
    "POST /api/marketplaces/preview": () =>
      new Response(
        JSON.stringify({
          error_code: "RATE_LIMITED",
          detail: "GitHub's API rate limit has been reached.",
          reset_at: "2027-01-15T08:00:00+00:00",
        }),
        { status: 429 }
      ),
  });
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={jest.fn()} page={page} />
  );
  const user = setupUser();
  await user.type(screen.getByLabelText("Repository"), "acme/plugins");
  await user.click(screen.getByRole("button", { name: "Continue" }));

  expect(
    within(await screen.findByRole("alert")).getByText(
      /^GitHub's API rate limit has been reached\. It resets at .+\. Connect GitHub to raise the limit\.$/
    )
  ).toBeInTheDocument();
});

test("the preview shows the plugins to add ten to a page", async () => {
  const [first] = previewFixture().entries;
  if (first === undefined) throw new Error("the fixture has no entry");
  const keys = Array.from(
    { length: 25 },
    (_, index) => `kit-${String(index + 1).padStart(2, "0")}`
  );
  mockFetch({
    "POST /api/marketplaces/preview": previewFixture({
      entries: keys.map((key) => ({ ...first, key, needs: [] })),
    }),
  });
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={jest.fn()} page={page} />
  );
  const user = await resolveSource();

  expect(
    screen.getByText("acme-plugins: 25 plugins to add")
  ).toBeInTheDocument();
  expect(screen.getByText("kit-10")).toBeInTheDocument();
  expect(screen.queryByText("kit-11")).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(screen.getByText("kit-11")).toBeInTheDocument();
  expect(screen.getByText("kit-20")).toBeInTheDocument();
  expect(screen.queryByText("kit-10")).not.toBeInTheDocument();
});

test("the preview lists a plugin from another repository as checked during sync", async () => {
  const preview = previewFixture();
  mockFetch({
    "POST /api/marketplaces/preview": {
      ...preview,
      entries: [
        ...preview.entries,
        {
          key: "remote-kit",
          path: null,
          source: "other/remote-kit",
          status: "checked_during_sync" as const,
          reason: null,
          reason_code: null,
          unused_parts: [],
          description: "Plugins from another repository.",
          version: "2.0.0",
          skills: [],
          needs: [],
          warnings: [],
        },
      ],
    },
  });
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={jest.fn()} page={page} />
  );
  const user = await resolveSource();

  expect(
    screen.getByText("acme-plugins: 2 plugins to add")
  ).toBeInTheDocument();
  const row = screen.getByRole("row", {
    name: "Show the details of remote-kit",
  });
  expect(
    within(row).getByText("Plugins from another repository.")
  ).toBeInTheDocument();
  expect(within(row).getByText("v2.0.0")).toBeInTheDocument();
  expect(within(row).getByText("Checked during sync")).toBeInTheDocument();
  expect(screen.queryByText("Cannot install")).not.toBeInTheDocument();

  await user.click(row);
  expect(
    within(await screen.findByRole("dialog")).getByText("From other/remote-kit")
  ).toBeInTheDocument();
});

test("a sync limit reason and a not yet supported plugin show their copy", async () => {
  const preview = previewFixture();
  const entry: Omit<
    MarketplacePreviewEntry,
    "key" | "status" | "reason" | "reason_code" | "unused_parts"
  > = {
    path: "plugins/kit",
    source: null,
    description: null,
    version: null,
    skills: [],
    needs: [],
    warnings: [],
  };
  mockFetch({
    "POST /api/marketplaces/preview": {
      ...preview,
      entries: [
        {
          ...entry,
          key: "big-kit",
          status: "blocked" as const,
          reason: "The server's English reason.",
          reason_code: "sync_limit" as const,
          unused_parts: [],
        },
        {
          ...entry,
          key: "command-kit",
          status: "not_supported" as const,
          reason: "Onyx runs only skills and MCP servers.",
          reason_code: "skills_and_mcp_only" as const,
          unused_parts: ["commands" as const, "agents" as const],
        },
      ],
    },
  });
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={jest.fn()} page={page} />
  );
  await resolveSource();

  // No entry will be added, so the table starts on every entry.
  expect(
    screen.getByText("acme-plugins: 0 plugins to add")
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "This sync reached its size or time limit before this plugin. Sync again to add or update it."
    )
  ).toBeInTheDocument();
  expect(screen.getByText("Not yet supported")).toBeInTheDocument();
  expect(
    screen.getByText(
      "Contains Commands and Agents, which Onyx doesn't run yet."
    )
  ).toBeInTheDocument();
});

test("the official marketplace button fills in Anthropic's marketplace and clears the folder and ref", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  render(
    <AddMarketplaceForm onClose={jest.fn()} onAdded={jest.fn()} page={page} />
  );
  await user.type(screen.getByLabelText("Repository"), "acme/plugins");
  await user.click(screen.getByRole("button", { name: "Expand Advanced" }));
  await user.type(screen.getByLabelText("Folder"), "catalog");
  await user.type(screen.getByLabelText("Branch, Tag or Commit"), "main");

  await user.click(
    screen.getByRole("button", {
      name: "Use Anthropic's official marketplace",
    })
  );

  expect(screen.getByLabelText("Repository")).toHaveValue(
    "anthropics/claude-plugins-official"
  );
  expect(screen.getByLabelText("Folder")).toHaveValue("");
  expect(screen.getByLabelText("Branch, Tag or Commit")).toHaveValue("");
});

test("previews and adds the workshop locally without sending a repository to GitHub", async () => {
  const fetchMock = mockFetch({});
  const onAdded = jest.fn();
  const now = Date.now();
  function Demo() {
    const { marketplaceDemo } = useMarketplaceExamples(
      skills,
      now,
      false,
      true,
      "basic"
    );
    return (
      <SeedContext.Provider value={{ marketplaceDemo }}>
        <AddMarketplaceForm onClose={jest.fn()} onAdded={onAdded} page={page} />
      </SeedContext.Provider>
    );
  }
  render(<Demo />);
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  await user.click(
    screen.getByRole("button", { name: "demo-studio/workshop" })
  );
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByText("Confirm Marketplace");
  await user.click(screen.getByRole("button", { name: "Add marketplace" }));
  expect(onAdded).toHaveBeenCalledWith(
    expect.objectContaining({
      repository: "demo-studio/workshop",
      scope: "personal",
    })
  );
  expect(fetchMock).not.toHaveBeenCalled();
});
