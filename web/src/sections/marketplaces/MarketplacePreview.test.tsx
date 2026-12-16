import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import type { MarketplacePreviewEntry } from "@/lib/marketplaces/types";
import { previewFixture } from "@/sections/marketplaces/__fixtures__/marketplace";
import MarketplacePreview from "@/sections/marketplaces/MarketplacePreview";

jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: false,
    isScopedManager: false,
  }),
}));

const SHARED_COMMANDS_WARNING =
  "Onyx skips 13 commands that use the plugin's files through CLAUDE_PLUGIN_ROOT, because Onyx does not give commands those files: modernize, modernize-assess.";
const HOOK_WARNING =
  "Onyx skips the hook file hooks/extra.json. It is not valid JSON.";

function entry(
  key: string,
  over: Partial<MarketplacePreviewEntry> = {}
): MarketplacePreviewEntry {
  return {
    key,
    path: `plugins/${key}`,
    source: null,
    status: "ok",
    reason: null,
    reason_code: null,
    unused_parts: [],
    description: null,
    version: null,
    skills: [],
    needs: [],
    warnings: [],
    ...over,
  };
}

/** The fixture's review-kit (ready) and broken-kit (blocked), and one entry
 * of each other kind. */
function mixedPreview() {
  return previewFixture({
    entries: [
      ...previewFixture().entries,
      entry("modernize-kit", {
        description: "Modernize a code base.",
        skills: [{ name: "plan", description: "Plan the work." }],
        warnings: [SHARED_COMMANDS_WARNING, HOOK_WARNING],
      }),
      entry("remote-kit", {
        path: null,
        source: "other/remote-kit",
        status: "checked_during_sync",
        description: "Plugins from another repository.",
      }),
      entry("plain-kit", { description: "A plugin that the sync reads." }),
      entry("agent-kit", {
        status: "not_supported",
        reason: "Onyx runs only skills and MCP servers.",
        reason_code: "skills_and_mcp_only",
        unused_parts: ["agents"],
      }),
    ],
  });
}

function rowOf(name: string): HTMLElement {
  const row = screen.getByText(name).closest("tr");
  if (!row) throw new Error(`No row for ${name}`);
  return row;
}

afterEach(() => jest.restoreAllMocks());

test("each plugin is one row with what it installs and one status", () => {
  render(<MarketplacePreview preview={mixedPreview()} />);

  const table = screen.getByRole("table", { name: "Plugins" });
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((header) => header.textContent)
  ).toEqual(["Plugin", "Installs", "Status"]);

  const review = within(rowOf("review-kit"));
  expect(review.getByText("Review pull requests.")).toBeInTheDocument();
  expect(review.getByText("v1.2.0")).toBeInTheDocument();
  expect(review.getByText("2 skills · 1 integration")).toBeInTheDocument();
  expect(review.getByText("Will install")).toBeInTheDocument();

  const modernize = within(rowOf("modernize-kit"));
  expect(modernize.getByText("1 skill")).toBeInTheDocument();
  expect(modernize.getByText("With skipped parts")).toBeInTheDocument();
  expect(modernize.queryByText("Will install")).not.toBeInTheDocument();
  // The reasons are in the details, not in the row.
  expect(screen.queryByText(SHARED_COMMANDS_WARNING)).not.toBeInTheDocument();

  const remote = within(rowOf("remote-kit"));
  expect(remote.getByText("Checked during sync")).toBeInTheDocument();
  expect(remote.queryByText(/skill|integration/)).not.toBeInTheDocument();

  expect(
    within(rowOf("plain-kit")).queryByText(/skill|integration/)
  ).not.toBeInTheDocument();
});

test("Installs counts only the kinds that the plugin has", () => {
  const linear = previewFixture().entries[0]?.needs[0];
  if (linear === undefined) throw new Error("the fixture has no need");
  render(
    <MarketplacePreview
      preview={previewFixture({
        entries: [
          entry("needs-kit", {
            needs: [linear, { ...linear, name: "notion" }],
          }),
          entry("one-each-kit", {
            skills: [{ name: "plan", description: "Plan the work." }],
            needs: [linear],
          }),
        ],
      })}
    />
  );

  expect(
    within(rowOf("needs-kit")).getByText("2 integrations")
  ).toBeInTheDocument();
  expect(
    within(rowOf("one-each-kit")).getByText("1 skill · 1 integration")
  ).toBeInTheDocument();
});

test("the table starts on the plugins that the heading counts", async () => {
  const user = setupUser();
  render(<MarketplacePreview preview={mixedPreview()} />);

  expect(
    screen.getByText("acme-plugins: 4 plugins to add")
  ).toBeInTheDocument();
  const filter = screen.getByRole("combobox", { name: "Filter by status" });
  expect(filter).toHaveValue("Will install (4)");
  expect(screen.getByText(/^Showing/)).toHaveTextContent("Showing 1–4 of 4");
  expect(screen.queryByText("broken-kit")).not.toBeInTheDocument();
  expect(screen.queryByText("agent-kit")).not.toBeInTheDocument();

  await user.click(filter);
  expect(
    (await screen.findAllByRole("option")).map((option) => option.textContent)
  ).toEqual([
    "All (6)",
    "Will install (4)",
    "With skipped parts (1)",
    "Cannot use (2)",
  ]);

  await user.click(screen.getByRole("option", { name: "Cannot use (2)" }));
  expect(screen.queryByText("review-kit")).not.toBeInTheDocument();
  const broken = within(rowOf("broken-kit"));
  expect(broken.getByText("The plugin has no skills.")).toBeInTheDocument();
  expect(broken.getByText("Cannot install")).toBeInTheDocument();
  const agent = within(rowOf("agent-kit"));
  expect(
    agent.getByText("Contains Agents, which Onyx doesn't run yet.")
  ).toBeInTheDocument();
  expect(agent.getByText("Not yet supported")).toBeInTheDocument();

  await user.click(filter);
  await user.click(
    await screen.findByRole("option", { name: "With skipped parts (1)" })
  );
  expect(screen.getByText("modernize-kit")).toBeInTheDocument();
  expect(screen.queryByText("review-kit")).not.toBeInTheDocument();
  expect(screen.queryByText("broken-kit")).not.toBeInTheDocument();

  await user.click(filter);
  await user.click(await screen.findByRole("option", { name: "All (6)" }));
  expect(screen.getByText(/^Showing/)).toHaveTextContent("Showing 1–6 of 6");
  expect(screen.getByText("review-kit")).toBeInTheDocument();
  expect(screen.getByText("broken-kit")).toBeInTheDocument();
});

test("a status with no entry is not an option", async () => {
  const user = setupUser();
  render(
    <MarketplacePreview
      preview={previewFixture({ entries: [entry("plain-kit")] })}
    />
  );

  await user.click(screen.getByRole("combobox", { name: "Filter by status" }));
  expect(
    (await screen.findAllByRole("option")).map((option) => option.textContent)
  ).toEqual(["All (1)", "Will install (1)"]);
});

test("with no plugin to add, the table starts on every entry", () => {
  render(
    <MarketplacePreview
      preview={previewFixture({
        entries: previewFixture().entries.filter(
          (item) => item.status === "blocked"
        ),
      })}
    />
  );

  expect(
    screen.getByText("acme-plugins: 0 plugins to add")
  ).toBeInTheDocument();
  expect(
    screen.getByRole("combobox", { name: "Filter by status" })
  ).toHaveValue("All (1)");
  expect(
    within(rowOf("broken-kit")).getByText("Cannot install")
  ).toBeInTheDocument();
});

test("the search matches the plugin name and its description", async () => {
  const user = setupUser();
  render(<MarketplacePreview preview={mixedPreview()} />);
  const search = screen.getByRole("searchbox", { name: "Search plugins" });

  await user.type(search, "another repository");
  expect(screen.getByText("remote-kit")).toBeInTheDocument();
  expect(screen.queryByText("review-kit")).not.toBeInTheDocument();

  await user.clear(search);
  await user.type(search, "modernize-k");
  expect(screen.getByText("modernize-kit")).toBeInTheDocument();
  expect(screen.queryByText("remote-kit")).not.toBeInTheDocument();

  await user.clear(search);
  await user.type(search, "no such plugin");
  expect(screen.getByText("No plugins match your search.")).toBeInTheDocument();
});

test("a row opens the plugin's skills, integrations and skipped parts", async () => {
  mockFetch({ "/api/integrations": [] });
  const user = setupUser();
  render(
    <MarketplacePreview
      preview={previewFixture({
        entries: previewFixture().entries.map((item) =>
          item.key === "review-kit"
            ? { ...item, warnings: [SHARED_COMMANDS_WARNING, HOOK_WARNING] }
            : item
        ),
      })}
    />
  );

  await user.click(
    screen.getByRole("row", { name: "Show the details of review-kit" })
  );

  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveAccessibleName(/^review-kit/);
  expect(dialog).toHaveAccessibleDescription("Review pull requests.");
  expect(within(dialog).getByText("Skills · 2")).toBeInTheDocument();
  expect(within(dialog).getByText("review, summarize")).toBeInTheDocument();
  expect(within(dialog).getByText("Integrations · 1")).toBeInTheDocument();
  const needs = within(dialog).getByRole("table", { name: "Integrations" });
  expect(within(needs).getByText("linear")).toBeInTheDocument();
  // The list only reads: it offers no control to connect or set up.
  expect(within(needs).queryByRole("button")).not.toBeInTheDocument();

  expect(within(dialog).getByText("Skipped by Onyx")).toBeInTheDocument();
  for (const warning of [SHARED_COMMANDS_WARNING, HOOK_WARNING]) {
    const line = within(dialog).getByText(warning);
    expect(line).toHaveClass("text-text-03");
    expect(line.className).not.toMatch(/status-(warning|error)/);
  }

  expect(within(dialog).getAllByRole("button")).toHaveLength(1);
  await user.click(within(dialog).getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("a plugin from another repository opens with its source line", async () => {
  const user = setupUser();
  render(<MarketplacePreview preview={mixedPreview()} />);

  await user.click(
    screen.getByRole("row", { name: "Show the details of remote-kit" })
  );

  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText("From other/remote-kit")).toBeInTheDocument();
  expect(within(dialog).queryByText("Skipped by Onyx")).not.toBeInTheDocument();
});

test("a row with nothing more to show does not open", async () => {
  const user = setupUser();
  render(<MarketplacePreview preview={mixedPreview()} />);

  expect(
    screen.queryByRole("row", { name: "Show the details of plain-kit" })
  ).not.toBeInTheDocument();
  await user.click(screen.getByText("plain-kit"));

  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("a failed preview shows the reason and no table", () => {
  render(
    <MarketplacePreview
      preview={previewFixture({
        status: "failed",
        name: null,
        reason: "No .claude-plugin/marketplace.json in catalog.",
        entries: [],
      })}
    />
  );

  expect(
    screen.getByText("Onyx cannot read this marketplace")
  ).toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

test("a marketplace with no entries says so", () => {
  render(<MarketplacePreview preview={previewFixture({ entries: [] })} />);

  expect(
    screen.getByText("This marketplace has no entries.")
  ).toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});
