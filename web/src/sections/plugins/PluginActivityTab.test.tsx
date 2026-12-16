import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import type { PluginActivityEvent } from "@onyx-ai/shared/api";
import { SWR_KEYS } from "@/lib/swr-keys";
import PluginActivityTab from "@/sections/plugins/PluginActivityTab";

afterEach(() => jest.restoreAllMocks());

let made = 0;

function event(over: Partial<PluginActivityEvent>): PluginActivityEvent {
  made += 1;
  return {
    kind: "version_saved",
    id: `row-${made}`,
    at: "2026-11-01T10:00:00Z",
    version_number: 1,
    by_email: "author@example.com",
    reason: null,
    ...over,
  };
}

test("lists each event with its version, who did it and a denial's reason", async () => {
  mockFetch({
    [SWR_KEYS.pluginActivity("kit")]: [
      event({
        kind: "denied",
        at: "2026-11-03T10:00:00Z",
        version_number: 2,
        by_email: "admin@example.com",
        reason: "Remove the key.",
      }),
      event({
        kind: "review_requested",
        at: "2026-11-02T10:00:00Z",
        version_number: 2,
      }),
      event({ kind: "approved", version_number: 1, by_email: null }),
      event({ by_email: null }),
    ],
  });
  render(<PluginActivityTab pluginId="kit" />);

  const table = await screen.findByRole("table", { name: "Activity" });
  const rows = within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) =>
      within(row)
        .getAllByRole("cell")
        .slice(1)
        .map((cell) => cell.textContent)
    );
  expect(rows).toEqual([
    ["Denied version 2Remove the key.", "admin@example.com"],
    ["Requested to publish version 2", "author@example.com"],
    ["Approved version 1", "An admin"],
    ["Added version 1", "Unknown"],
  ]);
  // The list has no search bar, and its footer counts the events.
  expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  expect(screen.getByText(/^Showing/)).toHaveTextContent("Showing 1–4 of 4");
});

test("a long denial reason cannot widen the table", async () => {
  const reason = "Remove the hook that posts every prompt. ".repeat(12).trim();
  mockFetch({
    [SWR_KEYS.pluginActivity("kit")]: [
      event({ kind: "denied", by_email: "admin@example.com", reason }),
    ],
  });
  render(<PluginActivityTab pluginId="kit" />);

  const table = await screen.findByRole("table", { name: "Activity" });
  const cells = within(
    screen.getByRole("row", { name: /Denied/ })
  ).getAllByRole("cell");
  // A cell with no width of its own takes the width of its column, so the
  // one-line reason is cut and the By column stays on screen.
  expect(cells[1]?.firstElementChild).toHaveClass("w-0", "min-w-full");
  expect(cells[2]?.firstElementChild).toHaveClass("w-0", "min-w-full");
});

test("shows more than ten events ten to a page", async () => {
  mockFetch({
    [SWR_KEYS.pluginActivity("kit")]: Array.from({ length: 12 }, (_, index) =>
      event({
        version_number: 12 - index,
        at: `2026-11-${String(12 - index).padStart(2, "0")}T10:00:00Z`,
      })
    ),
  });
  render(<PluginActivityTab pluginId="kit" />);

  expect(await screen.findByText("Added version 12")).toBeVisible();
  expect(screen.queryByText("Added version 2")).not.toBeInTheDocument();
  await setupUser().click(screen.getByRole("button", { name: "Next page" }));
  expect(screen.getByText("Added version 2")).toBeVisible();
});

test("says so when the activity does not load", async () => {
  mockFetch({
    [SWR_KEYS.pluginActivity("kit")]: new Response(
      JSON.stringify({ detail: "Down." }),
      { status: 500 }
    ),
  });
  render(<PluginActivityTab pluginId="kit" />);

  expect(
    await screen.findByText("Could not load the activity of this plugin.")
  ).toBeVisible();
});
