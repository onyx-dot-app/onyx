import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import type { PluginHook } from "@/lib/plugins/types";
import PluginHookList from "@/sections/plugins/PluginHookList";

function hook(over: Partial<PluginHook>): PluginHook {
  return {
    event: "PreToolUse",
    matcher: null,
    type: "command",
    command: "./check.sh",
    arguments: null,
    timeout_seconds: null,
    block_on_failure: false,
    unsupported_reason: null,
    supported: true,
    ...over,
  };
}

function cells(): (string | null)[][] {
  return within(screen.getByRole("table", { name: "Hooks" }))
    .getAllByRole("row")
    .slice(1)
    .map((row) =>
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent)
    );
}

test("each hook shows its event and tools, its command and whether Onyx runs it", () => {
  render(
    <PluginHookList
      hooks={[
        hook({ matcher: "Bash" }),
        hook({
          event: "Notification",
          type: "prompt",
          command: null,
          supported: false,
          unsupported_reason: "Onyx does not run Notification hooks yet.",
        }),
      ]}
    />
  );

  expect(cells()).toEqual([
    ["PreToolUseBash", "./check.sh", "Runs"],
    [
      "NotificationAll tools",
      "A prompt hookOnyx does not run Notification hooks yet.",
      "Skipped",
    ],
  ]);
  expect(screen.getByText(/^Showing/)).toHaveTextContent("Showing 1–2 of 2");
});

test("a list inside a preview has no footer for one page of hooks", () => {
  render(
    <PluginHookList hooks={[hook({}), hook({ event: "Stop" })]} embedded />
  );

  expect(cells()).toHaveLength(2);
  expect(screen.queryByText(/^Showing/)).not.toBeInTheDocument();
});

test("more than ten hooks show ten to a page", async () => {
  render(
    <PluginHookList
      hooks={Array.from({ length: 12 }, (_, index) =>
        hook({ command: `./step-${index + 1}.sh` })
      )}
    />
  );

  expect(screen.getByText("./step-10.sh")).toBeInTheDocument();
  expect(screen.queryByText("./step-11.sh")).not.toBeInTheDocument();
  await setupUser().click(screen.getByRole("button", { name: "Next page" }));
  expect(screen.getByText("./step-11.sh")).toBeInTheDocument();
});
