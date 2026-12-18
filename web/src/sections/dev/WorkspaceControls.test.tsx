import type { WorkspaceSeedState } from "@onyx-ai/shared/api";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import { SeedContext } from "@/lib/dev/hooks";
import { automations } from "@/lib/dev/catalogExamples";
import { recordedRuns, recordedTask } from "@/lib/dev/runs";
import { useScheduledTaskActions } from "@/sections/scheduledTasks/ScheduledTaskMenu";
import WorkspaceControls, { destinationAfterChange } from "./WorkspaceControls";

const empty: WorkspaceSeedState = {
  profiles: {},
  ids: {},
  run_chats: {},
  mock_chats: [],
  records: [],
  runs: [],
  gallery: { ids: [], total: 0, kept: 0 },
};
const task = automations(1_800_000_000_000)[0]!;
const seeded: WorkspaceSeedState = {
  ...empty,
  profiles: {
    plugins: "populated",
    projects: "populated",
    integrations: "populated",
    automations: "populated",
  },
  ids: {
    integrations: ["21"],
    projects: ["7"],
    project_chats: ["project-chat"],
  },
  run_chats: { "dev-task-1": "other", [task.id]: "report" },
  records: [
    {
      scope: "automations",
      id: task.id,
      state: "Succeeded",
      category: "Automations",
      title: task.name,
      detail: "Recorded",
    },
  ],
};

it.each([
  ["/app/customize/integrations/21", "/app/customize/integrations"],
  ["/app/customize/integrations/22", undefined],
  [
    "/app/customize/plugins?marketplaces=00000000-0000-0000-0000-000019861001",
    "/app/customize/plugins?marketplaces=",
  ],
  ["/app?projectId=7", "/app"],
  ["/app?chatId=report", "/app"],
  ["/app?chatId=project-chat", "/app"],
  ["/app?chatId=ordinary", undefined],
  ["/app/automations/dev-task-0", "/app/automations"],
])("only leaves deleted details at %s", (path, expected) => {
  const url = new URL(path!, "http://localhost");
  expect(destinationAfterChange(url, seeded, empty)).toBe(expected);
  expect(destinationAfterChange(url, seeded, seeded)).toBeUndefined();
});

function Controls() {
  const actions = useScheduledTaskActions(task);
  return (
    <>
      <button onClick={actions.runNow}>Run</button>
      <button onClick={actions.toggleStatus}>Pause</button>
    </>
  );
}

it("never sends demo actions to the scheduler, even before hydration", async () => {
  const user = setupUser();
  const executeDemo = jest.fn().mockResolvedValue(undefined);
  const fetch = jest
    .spyOn(globalThis, "fetch")
    .mockRejectedValue(new Error("Unexpected request"));
  try {
    const { rerender } = render(<Controls />);
    await user.click(screen.getByText("Run"));
    await user.click(screen.getByText("Pause"));
    rerender(
      <SeedContext.Provider value={{ workspace: seeded, executeDemo }}>
        <Controls />
      </SeedContext.Provider>
    );
    await user.click(screen.getByText("Run"));
    await user.click(screen.getByText("Pause"));
    expect(executeDemo.mock.calls).toEqual([
      [{ id: task.id, action: "run" }],
      [{ id: task.id, action: "pause" }],
    ]);
    expect(fetch).not.toHaveBeenCalled();
  } finally {
    fetch.mockRestore();
  }
});

it("links only successful demo runs to saved reports and bounds large histories", () => {
  const runs = recordedRuns(recordedTask(task, seeded), seeded.run_chats, true);
  expect(runs).toHaveLength(41);
  expect(new Set(runs.map((row) => row.id)).size).toBe(runs.length);
  for (const row of runs)
    expect(row.chat_session_id).toBe(
      row.status === "SUCCEEDED" ? "report" : null
    );
  expect(recordedRuns(task).every((row) => row.chat_session_id === null)).toBe(
    true
  );
});

jest.mock("next/navigation", () => ({
  ...jest.requireActual("@tests/setup/mocks/nextNavigation").nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

jest.mock("@/hooks/useChatSessions", () => () => ({
  refreshChatSessions: jest.fn(),
}));

it("keeps destructive workspace actions out of the current page controls", async () => {
  const user = setupUser();
  const change = jest.fn().mockResolvedValue(undefined);
  window.history.replaceState(null, "", "/app/automations");
  try {
    render(<WorkspaceControls state={seeded} saving={false} change={change} />);
    expect(screen.queryByText("Clear all demos")).not.toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Clear demo automations" })
    );
    expect(change).toHaveBeenCalledWith(
      { scope: "automations", action: "clear", preset: "populated" },
      expect.any(Function)
    );
    await user.click(screen.getByRole("button", { name: "Standard" }));
    await user.click(await screen.findByRole("option", { name: "Degraded" }));
    await user.click(screen.getByRole("button", { name: "Seed automations" }));
    expect(change).toHaveBeenCalledWith(
      { scope: "automations", action: "seed", preset: "degraded" },
      expect.any(Function)
    );
    await user.click(screen.getByRole("button", { name: "Local workspace" }));
    expect(await screen.findByText("Clear all demos")).toBeVisible();
  } finally {
    window.history.replaceState(null, "", "/");
  }
});

it("shows the actual mock model report before fixture history", () => {
  const run = {
    task_id: task.id,
    chat_session_id: "local-chat",
    started_at: task.created_at,
    finished_at: task.updated_at,
    summary: "Local response",
  };
  const updated = recordedTask(task, { ...seeded, runs: [run] });
  const history = recordedRuns(updated, {}, false, [run]);
  expect(history[0]).toMatchObject({
    chat_session_id: "local-chat",
    summary: "Local response",
    trigger_source: "MANUAL_RUN_NOW",
  });
  expect(
    history.filter((r) => r.chat_session_id === "local-chat")
  ).toHaveLength(1);
});
