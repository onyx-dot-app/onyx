import { render, screen } from "@tests/setup/test-utils";
import type { PluginHook } from "@/lib/plugins/types";
import PluginHookList from "@/sections/plugins/PluginHookList";

const hook: PluginHook = {
  event: "PreToolUse",
  matcher: null,
  type: "command",
  command: "echo hi",
  arguments: null,
  timeout_seconds: null,
  block_on_failure: false,
  unsupported_reason: null,
  supported: true,
};

test("a hook of a version that does not run for the user shows Paused", () => {
  render(<PluginHookList hooks={[hook]} paused />);
  expect(screen.getByText("Paused")).toBeInTheDocument();
  expect(screen.queryByText("Runs")).not.toBeInTheDocument();
});

test("a hook that runs shows Runs", () => {
  render(<PluginHookList hooks={[hook]} />);
  expect(screen.getByText("Runs")).toBeInTheDocument();
});
