import { render, screen } from "@tests/setup/test-utils";
import TaskActionPoliciesSummary from "@/sections/scheduledTasks/TaskActionPoliciesSummary";
import type { TaskIntegrationView } from "@/lib/scheduledTasks/taskTypes";

function integration(
  id: number,
  name: string,
  enabled: boolean,
  state: TaskIntegrationView["status"]["state"] = "connected"
): TaskIntegrationView {
  return {
    id,
    name,
    kind: "mcp",
    app_type: null,
    status: { state, reason: null },
    actions: [],
    enabled,
    action_settings: enabled ? { default: "inherit", actions: {} } : null,
    runnable: true,
  };
}

let mockData: TaskIntegrationView[] = [];
jest.mock("swr", () => ({
  ...jest.requireActual("swr"),
  __esModule: true,
  default: (key: string) => ({
    data: key === "/api/integrations" ? [] : mockData,
    mutate: jest.fn(),
  }),
}));

it("lists only enabled integrations as passive task context", () => {
  mockData = [
    integration(1, "Slack", true),
    integration(2, "Disabled app", false),
  ];
  render(
    <TaskActionPoliciesSummary url="/api/scheduled-tasks/task/action-policies" />
  );
  expect(screen.getByText("Slack")).toBeInTheDocument();
  expect(screen.queryByText("Disabled app")).not.toBeInTheDocument();
  expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("shows an explicit empty state when no integrations are enabled", () => {
  mockData = [integration(1, "Slack", false)];
  render(
    <TaskActionPoliciesSummary url="/api/scheduled-tasks/task/action-policies" />
  );
  expect(
    screen.getByText("No integrations turned on for this automation.")
  ).toBeInTheDocument();
  expect(screen.queryByText("Slack")).not.toBeInTheDocument();
});

it("warns about an enabled integration that needs sign-in", () => {
  mockData = [integration(1, "Braintrust", true, "not_connected")];
  render(
    <TaskActionPoliciesSummary url="/api/scheduled-tasks/task/action-policies" />
  );
  expect(screen.getByText("Braintrust needs sign-in.")).toBeInTheDocument();
});
