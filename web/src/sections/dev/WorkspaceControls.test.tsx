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
  revision: null,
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
    expect(change).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(change).toHaveBeenCalledWith(
      {
        scope: "automations",
        revision: null,
        include_modified: false,
        action: "clear",
        preset: "populated",
      },
      expect.any(Function)
    );
    await user.click(screen.getByRole("button", { name: "Standard" }));
    await user.click(await screen.findByRole("option", { name: "Degraded" }));
    await user.click(screen.getByRole("button", { name: "Seed automations" }));
    expect(change).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(change).toHaveBeenCalledWith(
      {
        scope: "automations",
        revision: null,
        include_modified: false,
        action: "seed",
        preset: "degraded",
      },
      expect.any(Function)
    );
    await user.click(screen.getByRole("button", { name: "Local workspace" }));
    expect(await screen.findByText("Clear all demos")).toBeVisible();
  } finally {
    window.history.replaceState(null, "", "/");
  }
});

it("repairs and resets an active scope independently", async () => {
  const user = setupUser();
  const change = jest.fn().mockResolvedValue(undefined);
  window.history.replaceState(null, "", "/app/automations");
  try {
    render(<WorkspaceControls state={seeded} saving={false} change={change} />);
    await user.click(screen.getByRole("button", { name: "Seed automations" }));
    expect(change).toHaveBeenCalledWith(
      {
        scope: "automations",
        revision: null,
        include_modified: false,
        action: "seed",
        preset: "populated",
      },
      expect.any(Function)
    );
    await user.click(
      screen.getByRole("button", { name: "Reset demo automations" })
    );
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(change).toHaveBeenLastCalledWith(
      {
        scope: "automations",
        revision: null,
        include_modified: false,
        action: "reset",
        preset: "populated",
      },
      expect.any(Function)
    );
  } finally {
    window.history.replaceState(null, "", "/");
  }
});

it.each<[string, string]>([
  ["Clear all demos", "clear"],
  ["Reset all demos", "reset"],
])(
  "asks before %s and clears the opt-in after cancel",
  async (title, action) => {
    const user = setupUser();
    const change = jest.fn().mockResolvedValue(undefined);
    const state = {
      ...empty,
      gallery: { ids: ["renamed"], total: 1, kept: 1 },
    };
    render(<WorkspaceControls state={state} saving={false} change={change} />);
    const open = async () => {
      await user.click(screen.getByRole("button", { name: "Local workspace" }));
      await user.click(await screen.findByText(title));
      expect(screen.getByText("Chats")).toBeVisible();
      expect(screen.getByRole("checkbox")).not.toBeChecked();
      await user.click(screen.getByRole("checkbox"));
    };
    await open();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(change).not.toHaveBeenCalled();
    await open();
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(change).toHaveBeenCalledWith(
      {
        scope: "all",
        action,
        preset: "populated",
        revision: null,
        include_modified: true,
      },
      expect.any(Function)
    );
  }
);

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

it("stays on edited details when cleanup stops tracking them", () => {
  const kept = {
    ...empty,
    retained: { integrations: ["21"], chats: ["report", "project-chat"] },
  };
  for (const path of [
    "/app/customize/integrations/21",
    "/app?chatId=report",
    "/app?chatId=project-chat",
  ]) {
    expect(
      destinationAfterChange(new URL(path, "http://localhost"), seeded, kept)
    ).toBeUndefined();
  }
});

it.each(["/admin/plugins", "/app/customize/plugins"])(
  "leaves only removed marketplace copies after reset in %s",
  (base) => {
    const market = "00000000-0000-0000-0000-000019861200";
    const plugin = "00000000-0000-0000-0000-000019860210";
    const removed = new Set([market, plugin]);
    const destination = (path: string) =>
      destinationAfterChange(
        new URL(base + path, "http://localhost"),
        seeded,
        seeded,
        removed
      );
    expect(destination("?marketplaces=" + market)).toBe(
      base + "?marketplaces="
    );
    expect(destination("/" + plugin)).toBe(base);
    expect(
      destination("?marketplaces=00000000-0000-0000-0000-000019861000")
    ).toBeUndefined();
  }
);

it("confirms only preset replacements when seeding a mixed workspace", async () => {
  const user = setupUser();
  const change = jest.fn().mockResolvedValue(undefined);
  const state: WorkspaceSeedState = {
    ...seeded,
    profiles: { ...seeded.profiles, plugins: "large" },
  };
  render(<WorkspaceControls state={state} saving={false} change={change} />);
  await user.click(screen.getByRole("button", { name: "Local workspace" }));
  await user.click(await screen.findByText("Seed all"));
  expect(change).not.toHaveBeenCalled();
  expect(screen.getByText("Plugins and marketplaces")).toBeVisible();
  expect(screen.queryByText("Automations")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Confirm" }));
  expect(change).toHaveBeenCalledWith(
    {
      scope: "all",
      action: "seed",
      preset: "populated",
      revision: null,
      include_modified: false,
    },
    expect.any(Function)
  );
});

it("requires a new confirmation after another client resets the workspace", async () => {
  const user = setupUser();
  const change = jest.fn().mockResolvedValue(undefined);
  const state = { ...seeded, revision: "reviewed" };
  const { rerender } = render(
    <WorkspaceControls state={state} saving={false} change={change} />
  );
  const open = async () => {
    await user.click(screen.getByRole("button", { name: "Local workspace" }));
    await user.click(await screen.findByText("Clear all demos"));
  };
  await open();
  rerender(
    <WorkspaceControls
      state={{ ...state, revision: "replacement" }}
      saving={false}
      change={change}
    />
  );
  expect(
    screen.queryByRole("button", { name: "Confirm" })
  ).not.toBeInTheDocument();
  expect(change).not.toHaveBeenCalled();
  await open();
  await user.click(screen.getByRole("button", { name: "Confirm" }));
  expect(change).toHaveBeenCalledWith(
    expect.objectContaining({ revision: "replacement" }),
    expect.any(Function)
  );
});
