import type { ChangedSkill } from "@onyx-ai/shared/api";
import { act, render, screen, waitFor, within } from "@tests/setup/test-utils";
import { NextIntlClientProvider } from "next-intl";
import koreanMessages from "@/i18n/messages/ko.json";
import { Message } from "@/app/app/types";
import { upsertMessages } from "@/app/app/services/messageTree";
import {
  FileToolName,
  LIBRARY_WRITE_TOOL_TYPE,
  ObjTypes,
  Packet,
  PacketType,
  Placement,
  StopReason,
} from "@/app/app/services/streamingModels";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import AgentMessage from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
import { FullChatState } from "@/lib/timeline/chat/message/messageComponents/types";
import type { MinimalAgent } from "@/lib/agents/types";
import { refreshChangedSkills } from "@/lib/skills/cache";

/** A failed step's row carries a red icon and the word "Failed" beside its
 *  title. */
function expectFailedWord(title: HTMLElement) {
  const row = title.closest<HTMLElement>(".opal-line");
  expect(row).not.toBeNull();
  expect(within(row!).getByText("Failed")).toBeInTheDocument();
  expect(row!.querySelector("svg")).toHaveStyle({
    color: "var(--status-error-05)",
  });
}

jest.mock("@/lib/skills/cache", () => ({
  ...jest.requireActual("@/lib/skills/cache"),
  refreshChangedSkills: jest.fn(() => Promise.resolve()),
}));

jest.mock("@/providers/VoiceModeProvider", () => ({
  useVoiceMode: () => ({
    resetTTS: jest.fn(),
    streamTTS: jest.fn(),
    stopTTS: jest.fn(),
    revealedCharCount: 0,
    autoPlayback: false,
    isAudioSyncActive: false,
    activeMessageNodeId: null,
    isAwaitingAutoPlaybackStart: false,
  }),
}));

const SESSION_ID = "session-1";
const USER_NODE_ID = 1;
const ANSWER_NODE_ID = 2;

const agent: MinimalAgent = {
  id: 0,
  name: "Default Chat",
  description: "",
  tools: [],
  starter_messages: null,
  document_sets: [],
  is_public: true,
  is_listed: true,
  display_priority: null,
  is_featured: false,
  builtin_persona: true,
  owner: null,
  owner_group: null,
  user_permission: "VIEWER",
};
const chatState: FullChatState = { agent };

const at =
  (placement: Placement) =>
  (obj: ObjTypes): Packet => ({ placement, obj });

const sectionEnd: ObjTypes = { type: PacketType.SECTION_END };

/** Matches the element whose whole text, its children's included, is `text`:
 * a status names its path in a code element. */
function wholeText(text: string) {
  return (_content: string, element: Element | null) =>
    element?.textContent === text &&
    Array.from(element.children).every((child) => child.textContent !== text);
}

function answer(turn_index: number): Packet[] {
  const packet = at({ turn_index, tab_index: 0 });
  return [
    packet({
      type: PacketType.MESSAGE_START,
      id: "answer",
      content: "",
      final_documents: null,
    }),
    packet({ type: PacketType.MESSAGE_DELTA, content: "Done." }),
    packet({ type: PacketType.STOP, stop_reason: StopReason.FINISHED }),
  ];
}

function renderMessage(packets: Packet[]) {
  return (
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
}

async function openRun() {
  const fold = screen.queryByRole("button", { name: /^\d+ steps?$/ });
  if (fold?.getAttribute("aria-expanded") === "false") {
    await act(async () => fold.click());
  }
  for (const step of screen.queryAllByRole("button", { expanded: false })) {
    await act(async () => step.click());
  }
}

async function expandTimeline() {
  await screen.findByText("Done.");
  await openRun();
}

const PATCH = [
  "*** Begin Patch",
  "*** Add File: new.py",
  "+print('hi')",
  "*** Update File: old.py",
  "*** Move to: moved.py",
  "@@",
  "-a = 1",
  "+a = 2",
  "*** End Patch",
].join("\n");

beforeEach(() => {
  const messageTree = upsertMessages(
    new Map(),
    [USER_NODE_ID, ANSWER_NODE_ID].map(
      (nodeId): Message => ({
        nodeId,
        parentNodeId: nodeId === USER_NODE_ID ? null : USER_NODE_ID,
        type: nodeId === USER_NODE_ID ? "user" : "assistant",
        message: "",
        files: [],
        toolCall: null,
        packets: [],
      })
    ),
    true
  );
  const store = useChatSessionStore.getState();
  store.createSession(SESSION_ID, { messageTree, chatState: "input" });
  store.setCurrentSession(SESSION_ID);
});

afterEach(() => {
  useChatSessionStore.setState({ currentSessionId: null, sessions: new Map() });
});

test("a command shows its output while it runs and how it ended", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const running = [
    call({
      type: PacketType.EXEC_COMMAND_START,
      cmd: "make test",
      workdir: "/home/onyx/workspaces/abc",
    }),
    call({ type: PacketType.EXEC_OUTPUT_DELTA, text: "collecting\n" }),
    ...Array.from({ length: 8 }, (_, index) =>
      call({
        type: PacketType.EXEC_OUTPUT_DELTA,
        text: `test_${index + 1} ok\n`,
      })
    ),
  ];
  const view = render(renderMessage(running));
  try {
    expect(
      (await screen.findAllByText("Running make...")).length
    ).toBeGreaterThan(0);
    await openRun();
    expect(view.container).toHaveTextContent("$ make test");
    // While it runs, the whole output streams in; the panel follows its
    // newest line.
    expect(screen.getByText(/collecting[\s\S]*test_8 ok/)).toBeInTheDocument();

    // The saved output is what the model saw, cut by tokens; it replaces the
    // live preview.
    view.rerender(
      renderMessage([
        ...running,
        call({ type: PacketType.EXEC_OUTPUT_DELTA, text: "test_9 ok\n" }),
        call({
          type: PacketType.EXEC_END,
          exit_code: 2,
          completion: "exited",
          session_id: null,
          wall_time_seconds: 1.5,
          truncated: true,
          output: "collecting\n…12 tokens truncated…\n1 failed\n",
          error: null,
        }),
        call(sectionEnd),
        ...answer(1),
      ])
    );
    await expandTimeline();
    expect(screen.getByText("make exited with code 2")).toBeInTheDocument();
    expect(view.container).toHaveTextContent("# in /home/onyx/workspaces/abc");
    expect(
      screen.getByText(/collecting\s+…12 tokens truncated…\s+1 failed/)
    ).toBeInTheDocument();
    expect(view.container).not.toHaveTextContent("test_9 ok");
    // The title carries the exit code, so the panel does not repeat it.
    expect(view.container).not.toHaveTextContent("Exit code 2");
    expect(screen.getByText("Output truncated")).toBeInTheDocument();
    expectFailedWord(screen.getByText("make exited with code 2"));
  } finally {
    view.unmount();
  }
});

test("command output keeps its terminal colors", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      call({
        type: PacketType.EXEC_COMMAND_START,
        cmd: "make test",
        workdir: null,
      }),
      call({
        type: PacketType.EXEC_OUTPUT_DELTA,
        text: "\u001b[32m3 passed\u001b[0m, \u001b[31m1 failed\u001b[0m\n",
      }),
    ])
  );
  try {
    await openRun();
    const failed = await screen.findByText("1 failed");
    expect(failed).toHaveStyle({ color: "var(--opal-ansi-1)" });
    expect(screen.getByText("3 passed")).toHaveStyle({
      color: "var(--opal-ansi-2)",
    });
    expect(view.container).not.toHaveTextContent("\u001b");
  } finally {
    view.unmount();
  }
});

test("session input shows typed keys, and polls show the session state", async () => {
  const sent = at({ turn_index: 0, tab_index: 0 });
  const polled = at({ turn_index: 1, tab_index: 0 });
  const failed = at({ turn_index: 2, tab_index: 0 });
  const failedInput = at({ turn_index: 3, tab_index: 0 });
  const started = at({ turn_index: 4, tab_index: 0 });
  const end = {
    type: PacketType.EXEC_END,
    exit_code: null,
    wall_time_seconds: 0.2,
    truncated: false,
    output: "",
    error: null,
  } as const;
  const view = render(
    renderMessage([
      sent({
        type: PacketType.WRITE_STDIN_START,
        session_id: "7",
        chars: "\u0003",
      }),
      sent({ ...end, completion: null, session_id: "7" }),
      sent(sectionEnd),
      polled({
        type: PacketType.WRITE_STDIN_START,
        session_id: "7",
        chars: "",
      }),
      polled({
        ...end,
        completion: "signaled",
        session_id: null,
        output: "^C received",
      }),
      polled(sectionEnd),
      failed({ type: PacketType.EXEC_COMMAND_START, cmd: "ls", workdir: null }),
      failed({
        ...end,
        completion: null,
        session_id: null,
        output: null,
        error: "Sandbox is unavailable",
      }),
      failed(sectionEnd),
      failedInput({
        type: PacketType.WRITE_STDIN_START,
        session_id: "9",
        chars: "y\n",
      }),
      failedInput({
        ...end,
        completion: null,
        session_id: null,
        output: null,
        error: "Session 9 has ended",
      }),
      failedInput(sectionEnd),
      started({
        type: PacketType.EXEC_COMMAND_START,
        cmd: "npm run dev",
        workdir: null,
      }),
      started({ ...end, completion: null, session_id: "12" }),
      started(sectionEnd),
      ...answer(5),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getByText("Sent Ctrl+C to session 7")).toBeInTheDocument();
    expect(screen.queryByText(/^Interrupted/)).not.toBeInTheDocument();
    expect(screen.getByText("^C")).toBeInTheDocument();
    expect(screen.getByText("Still running (session 7)")).toBeInTheDocument();
    expect(screen.queryByText("Checked session 7")).not.toBeInTheDocument();
    expect(screen.getByText("Stopped by a signal")).toBeInTheDocument();
    expect(screen.getByText("Could not run ls")).toBeInTheDocument();
    expect(screen.getByText("Sandbox is unavailable")).toBeInTheDocument();
    expect(
      screen.getByText("Could not send input to session 9")
    ).toBeInTheDocument();
    expect(screen.getByText("Session 9 has ended")).toBeInTheDocument();
    // A command still running at its end has only started.
    expect(screen.getByText("Started npm")).toBeInTheDocument();
    expect(screen.getByText("Still running (session 12)")).toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a poll that reports a command deadline shows the time limit in its title", async () => {
  const poll = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      poll({ type: PacketType.WRITE_STDIN_START, session_id: "7", chars: "" }),
      poll({
        type: PacketType.EXEC_END,
        completion: "deadline_exceeded",
        exit_code: null,
        session_id: null,
        wall_time_seconds: 1,
        truncated: false,
        output: "",
        error: null,
      }),
      poll(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    const title = screen.getByText("Stopped at its time limit");
    expect(screen.queryByText("Checked session 7")).not.toBeInTheDocument();
    expectFailedWord(title);
  } finally {
    view.unmount();
  }
});

// Renderer contract: the backend renderer starts a write_stdin call whose
// arguments are wrong-typed with an empty session ID.
test("a session call without a session ID leaves the session out", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      call({ type: PacketType.WRITE_STDIN_START, session_id: "", chars: "" }),
      call({
        type: PacketType.EXEC_END,
        exit_code: null,
        wall_time_seconds: null,
        truncated: false,
        output: null,
        completion: null,
        session_id: null,
        error: "session_id: Input should be a valid string",
      }),
      call(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getByText("Could not check the session")).toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a patch lists the files it changed, and a failed patch says why", async () => {
  const applied = at({ turn_index: 0, tab_index: 0 });
  const rejected = at({ turn_index: 1, tab_index: 0 });
  const view = render(
    renderMessage([
      applied({
        type: PacketType.APPLY_PATCH_START,
        patch: PATCH,
        tool_name: "apply_patch",
      }),
      applied({
        type: PacketType.APPLY_PATCH_END,
        files: [
          { path: "new.py", change: "add", move_path: null },
          { path: "old.py", change: "update", move_path: "moved.py" },
        ],
        error: null,
      }),
      applied(sectionEnd),
      rejected({
        type: PacketType.APPLY_PATCH_START,
        patch: PATCH,
        tool_name: "apply_patch",
      }),
      rejected({
        type: PacketType.APPLY_PATCH_END,
        files: [],
        error: "Failed to find expected lines in old.py",
      }),
      rejected(sectionEnd),
      ...answer(2),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getByText("Edited 2 files")).toBeInTheDocument();
    expect(screen.getAllByText("new.py")).toHaveLength(2);
    // A moved file's title is where it went; its first row, where from.
    expect(screen.getAllByText("moved.py")).toHaveLength(2);
    expect(screen.getAllByText("Moved from old.py")).toHaveLength(2);
    expect(screen.getAllByText("print('hi')")).toHaveLength(2);
    expect(screen.getAllByText("a = 2")).toHaveLength(2);
    // The diffs name the changed files, so no file list repeats them.
    expect(view.container).not.toHaveTextContent(/A new\.py/);
    expect(screen.getByText("Could not edit files")).toBeInTheDocument();
    expect(
      screen.getByText("Failed to find expected lines in old.py")
    ).toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a patch shows its line counts in the header, and a failed one does not", async () => {
  const applied = at({ turn_index: 0, tab_index: 0 });
  const rejected = at({ turn_index: 1, tab_index: 0 });
  const view = render(
    renderMessage([
      applied({
        type: PacketType.APPLY_PATCH_START,
        patch: PATCH,
        tool_name: "apply_patch",
      }),
      applied({
        type: PacketType.APPLY_PATCH_END,
        files: [
          { path: "new.py", change: "add", move_path: null },
          { path: "old.py", change: "update", move_path: "moved.py" },
        ],
        error: null,
      }),
      applied(sectionEnd),
      rejected({
        type: PacketType.APPLY_PATCH_START,
        patch: PATCH,
        tool_name: "apply_patch",
      }),
      rejected({
        type: PacketType.APPLY_PATCH_END,
        files: [],
        error: "Failed to find expected lines in old.py",
      }),
      rejected(sectionEnd),
      ...answer(2),
    ])
  );
  try {
    await expandTimeline();
    // The patch adds two lines and removes one. Only the applied step's
    // header shows the total; each file's panel shows its own counts, in
    // both steps.
    expect(
      screen.getAllByRole("group", { name: "2 additions, 1 deletion" })
    ).toHaveLength(1);
    expect(
      screen.getAllByRole("group", { name: "1 addition, 1 deletion" })
    ).toHaveLength(2);
    expect(
      screen.getAllByRole("group", { name: "1 addition, 0 deletions" })
    ).toHaveLength(2);
    expect(screen.getAllByText("print('hi')").length).toBeGreaterThan(0);
  } finally {
    view.unmount();
  }
});

function fileProgress(tool_name: FileToolName, paths: string[]): ObjTypes {
  return { type: PacketType.FILE_TOOL_PROGRESS, tool_name, paths };
}

/** The text of a message's steps, from `from` on: the run header measures
 * the live thinking time, which the steps do not depend on. */
async function stepsText(packets: Packet[], from: string): Promise<string> {
  const view = render(renderMessage(packets));
  try {
    await openRun();
    await screen.findAllByText(wholeText(from));
    const text = view.container.textContent ?? "";
    return text.slice(text.indexOf(from));
  } finally {
    view.unmount();
  }
}

test("a write shows its progress while it streams, then the replayed card", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const streaming = [
    call(fileProgress("write", [])),
    call(fileProgress("write", ["report.md"])),
  ];
  const finished = [
    call({
      type: PacketType.APPLY_PATCH_START,
      patch:
        "*** Begin Patch\n*** Add File: report.md\n+# Report\n*** End Patch",
      tool_name: "write",
    }),
    call({
      type: PacketType.APPLY_PATCH_END,
      files: [{ path: "report.md", change: "add", move_path: null }],
      error: null,
    }),
    call(sectionEnd),
    ...answer(1),
  ];
  const replayed = await stepsText(finished, "Created report.md");

  const view = render(renderMessage(streaming));
  try {
    const progress = wholeText("Writing report.md…");
    expect((await screen.findAllByText(progress)).length).toBeGreaterThan(0);

    view.rerender(renderMessage([...streaming, ...finished.slice(0, 1)]));
    await openRun();
    expect(view.container).not.toHaveTextContent("Writing");
  } finally {
    view.unmount();
  }
  expect(
    await stepsText([...streaming, ...finished], "Created report.md")
  ).toBe(replayed);
});

test("a patch counts its files while it streams, then matches its replay", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const streaming = [
    call(fileProgress("apply_patch", [])),
    call(fileProgress("apply_patch", ["new.py", "old.py"])),
  ];
  const finished = [
    call({
      type: PacketType.APPLY_PATCH_START,
      patch: PATCH,
      tool_name: "apply_patch",
    }),
    call({
      type: PacketType.APPLY_PATCH_END,
      files: [
        { path: "new.py", change: "add", move_path: null },
        { path: "old.py", change: "update", move_path: "moved.py" },
      ],
      error: null,
    }),
    call(sectionEnd),
    ...answer(1),
  ];
  const view = render(renderMessage(streaming));
  try {
    await screen.findAllByText("Patching 2 files…");
    expect(screen.queryByText("new.py")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
  expect(await stepsText([...streaming, ...finished], "Edited 2 files")).toBe(
    await stepsText(finished, "Edited 2 files")
  );
});

test("an edit names its file", async () => {
  const view = render(
    renderMessage([
      at({ turn_index: 0, tab_index: 0 })(fileProgress("edit", ["src/app.py"])),
    ])
  );
  try {
    expect(
      (await screen.findAllByText(wholeText("Editing src/app.py…"))).length
    ).toBeGreaterThan(0);
  } finally {
    view.unmount();
  }
});

const SKILL_MD_PATCH = [
  "*** Begin Patch",
  "*** Add File: standup/SKILL.md",
  "+---",
  "+name: standup",
  "+description: Write a standup update.",
  "+---",
  "*** End Patch",
].join("\n");

test("a skill write names the skill it created, links to it, and refreshes the skill lists", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const streaming = [call(fileProgress("skill_write", ["standup/SKILL.md"]))];
  const view = render(renderMessage(streaming));
  try {
    expect(
      (await screen.findAllByText(wholeText("Writing standup/SKILL.md…")))
        .length
    ).toBeGreaterThan(0);
    view.rerender(
      renderMessage([
        ...streaming,
        call({
          type: PacketType.APPLY_PATCH_START,
          patch: SKILL_MD_PATCH,
          tool_name: "skill_write",
        }),
        call({
          type: PacketType.APPLY_PATCH_END,
          files: [{ path: "standup/SKILL.md", change: "add", move_path: null }],
          error: null,
          skills: [
            { id: "skill-1", name: "standup", created: true, changed: true },
          ],
        }),
        call(sectionEnd),
        ...answer(1),
      ])
    );
    await expandTimeline();
    expect(
      (await screen.findAllByText(wholeText("Created skill standup"))).length
    ).toBeGreaterThan(0);
    expect(
      screen.getByText("New skill, private to you and on in your chats")
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open" })).toHaveAttribute(
      "href",
      "/app/customize/skills/skill-1"
    );
    await waitFor(() =>
      expect(refreshChangedSkills).toHaveBeenCalledWith(expect.anything(), [
        "skill-1",
      ])
    );
  } finally {
    view.unmount();
  }
});

function skillPatchCall(turn_index: number, skills: ChangedSkill[]): Packet[] {
  const call = at({ turn_index, tab_index: 0 });
  return [
    call({
      type: PacketType.APPLY_PATCH_START,
      patch: SKILL_MD_PATCH,
      tool_name: "skill_apply_patch",
    }),
    call({
      type: PacketType.APPLY_PATCH_END,
      files: [{ path: "standup/SKILL.md", change: "update", move_path: null }],
      error: null,
      skills,
    }),
    call(sectionEnd),
  ];
}

function skillPatchEnd(skills: ChangedSkill[]): Packet[] {
  return [...skillPatchCall(0, skills), ...answer(1)];
}

test("a skill patch that saved two skills counts them", async () => {
  const view = render(
    renderMessage(
      skillPatchEnd([
        { id: "skill-1", name: "standup", created: false, changed: true },
        { id: "skill-2", name: "retro", created: true, changed: true },
      ])
    )
  );
  try {
    await expandTimeline();
    expect(screen.getAllByText("Changed 2 skills").length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: "Open" })).toHaveLength(2);
  } finally {
    view.unmount();
  }
});

test("a skill patch names the one skill it saved, and an unchanged one refreshes nothing", async () => {
  jest.mocked(refreshChangedSkills).mockClear();
  const view = render(
    renderMessage(
      skillPatchEnd([
        { id: "skill-1", name: "standup", created: false, changed: true },
        { id: "skill-2", name: "retro", created: false, changed: false },
      ])
    )
  );
  try {
    await expandTimeline();
    expect(
      screen.getAllByText(wholeText("Updated skill standup")).length
    ).toBeGreaterThan(0);
    expect(screen.getByText("Saved a new version")).toBeInTheDocument();
    expect(screen.getByText("Nothing new to save")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "Open" })).toHaveLength(2);
    await waitFor(() =>
      expect(refreshChangedSkills).toHaveBeenCalledWith(expect.anything(), [
        "skill-1",
      ])
    );
  } finally {
    view.unmount();
  }
});

test("a skill patch that saved nothing says so", async () => {
  const view = render(
    renderMessage(
      skillPatchEnd([
        { id: "skill-1", name: "standup", created: false, changed: false },
        { id: "skill-2", name: "retro", created: false, changed: false },
      ])
    )
  );
  try {
    await expandTimeline();
    expect(screen.getAllByText("No skills changed").length).toBeGreaterThan(0);
  } finally {
    view.unmount();
  }
});

test("skill saves refresh the skill lists while the run card folds their steps away", async () => {
  jest.mocked(refreshChangedSkills).mockClear();
  const ids = Array.from({ length: 6 }, (_, index) => `skill-${index}`);
  const view = render(
    renderMessage([
      ...ids.flatMap((id, index) =>
        skillPatchCall(index, [
          { id, name: "standup", created: false, changed: true },
        ])
      ),
      ...answer(ids.length),
    ])
  );
  try {
    await screen.findByText("Done.");
    expect(screen.getByText("6 steps")).toBeInTheDocument();
    expect(screen.queryByText("Saved a new version")).not.toBeInTheDocument();
    await waitFor(() =>
      expect(refreshChangedSkills).toHaveBeenCalledWith(expect.anything(), ids)
    );
  } finally {
    view.unmount();
  }
});

test("a failed skill edit says why and links to no skill", async () => {
  jest.mocked(refreshChangedSkills).mockClear();
  const call = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      call({
        type: PacketType.APPLY_PATCH_START,
        patch:
          "*** Begin Patch\n*** Update File: standup/SKILL.md\n@@\n-three\n+five\n*** End Patch",
        tool_name: "skill_edit",
      }),
      call({
        type: PacketType.APPLY_PATCH_END,
        files: [],
        error: "You cannot edit a skill in folder 'standup/'",
      }),
      call(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(
      screen.getAllByText(wholeText("Could not edit standup/SKILL.md")).length
    ).toBeGreaterThan(0);
    expect(
      screen.getByText("You cannot edit a skill in folder 'standup/'")
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "Open" })
    ).not.toBeInTheDocument();
    expect(refreshChangedSkills).not.toHaveBeenCalled();
  } finally {
    view.unmount();
  }
});

/** Turns motion on, which jsdom's setup reduces, so a title that swaps
 * through an animation would keep its old text and element. */
function allowMotion() {
  return jest.spyOn(window, "matchMedia").mockImplementation(
    (query) =>
      ({
        matches: false,
        media: query,
        addEventListener: jest.fn(),
        removeEventListener: jest.fn(),
      }) as unknown as MediaQueryList
  );
}

test("a call names its file once the path arrives, in the same title element", async () => {
  const motion = allowMotion();
  const call = at({ turn_index: 0, tab_index: 0 });
  const view = render(renderMessage([call(fileProgress("edit", []))]));
  try {
    const titles = await screen.findAllByText("Editing a file…");
    // A remounted title would restart its animation.
    view.rerender(renderMessage([call(fileProgress("edit", ["src/app.py"]))]));
    for (const title of titles) {
      await waitFor(() =>
        expect(title).toHaveTextContent("Editing src/app.py…")
      );
      expect(title).toBeInTheDocument();
    }
  } finally {
    view.unmount();
    motion.mockRestore();
  }
});

test("sandbox text is isolated in markup, and paths show without bidi controls", async () => {
  const path = "a\u2069\u202Eb.py";
  const streaming = at({ turn_index: 0, tab_index: 0 });
  const patched = at({ turn_index: 1, tab_index: 0 });
  const published = at({ turn_index: 2, tab_index: 0 });
  const view = render(
    renderMessage([
      patched({
        type: PacketType.APPLY_PATCH_START,
        patch: `*** Begin Patch\n*** Add File: ${path}\n+x\n*** End Patch`,
        tool_name: "apply_patch",
      }),
      patched({
        type: PacketType.APPLY_PATCH_END,
        files: [{ path, change: "add", move_path: null }],
        error: `Could not write ${path}`,
      }),
      patched(sectionEnd),
      published({
        type: PacketType.PUBLISH_FILES_START,
        files: [{ path: `out/${path}`, title: "\u202Bnotes" }],
        description: null,
      }),
      streaming(fileProgress("write", [path])),
    ])
  );
  try {
    // Displayed paths and labels drop their bidi controls, and markup
    // isolates them, so copied text has no hidden characters.
    expect(
      (await screen.findAllByText(wholeText("Writing ab.py…"))).length
    ).toBeGreaterThan(0);
    for (const code of screen.getAllByText("ab.py", { selector: "code" })) {
      expect(code).toHaveAttribute("dir", "ltr");
    }
    await openRun();
    expect(screen.getByText("ab.py", { selector: "p" })).toBeInTheDocument();
    expect(screen.getAllByText("notes").length).toBeGreaterThan(0);
    // The patch and the error keep the sandbox's text, inside an isolate.
    expect(screen.getByText("x").closest("[dir]")).toHaveAttribute(
      "dir",
      "ltr"
    );
    expect(
      screen.getByText(`Could not write ${path}`).closest("[dir]")
    ).toHaveAttribute("dir", "ltr");
  } finally {
    view.unmount();
  }
});

test("a patch stopped while it streams shows only that it stopped, as on replay", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const stop = at({ turn_index: 1, tab_index: 0 })({
    type: PacketType.STOP,
    stop_reason: StopReason.USER_CANCELLED,
  });
  const progress = call(fileProgress("apply_patch", ["new.py"]));
  // A stop before the call's start: the live card keeps no partial progress.
  const view = render(renderMessage([progress, stop]));
  try {
    await openRun();
    expect((await screen.findAllByText("Stopped")).length).toBeGreaterThan(0);
    expect(screen.queryByText("new.py")).not.toBeInTheDocument();
    expect(screen.queryByText(/Patching/)).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
  // The stopped call's start and end follow its progress live; replay sends
  // them alone.
  const stopped = [
    call({
      type: PacketType.APPLY_PATCH_START,
      patch: "*** Begin Patch\n*** Add File: new.py\n+x",
      tool_name: "apply_patch",
    }),
    call(sectionEnd),
    stop,
  ];
  expect(await stepsText([progress, ...stopped], "Stopped")).toBe(
    await stepsText(stopped, "Stopped")
  );
});

test("a patch whose call fails after its progress shows only the error", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      call(fileProgress("apply_patch", ["new.py", "old.py"])),
      call({
        type: PacketType.APPLY_PATCH_START,
        patch: PATCH,
        tool_name: "apply_patch",
      }),
      call({
        type: PacketType.APPLY_PATCH_END,
        files: [],
        error: "Permission denied",
      }),
      call(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getByText("Could not edit files")).toBeInTheDocument();
    expect(screen.getByText("Permission denied")).toBeInTheDocument();
    // The progress title is gone; the patch names its files.
    expect(screen.queryByText(/Patching/)).not.toBeInTheDocument();
    expect(screen.getByText("new.py")).toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test.each([
  [
    "names the file of a patch with one target",
    "*** Begin Patch\n*** Add File: a.txt\n+one\n*** End Patch\n",
    "Could not edit a.txt",
  ],
  [
    "names no file when an indented header adds a second target",
    "*** Begin Patch\n*** Add File: a.txt\n+one\n  *** Add File: b.txt\n+two\n*** End Patch\n",
    "Could not edit files",
  ],
])("a failed patch %s", async (_, patch, title) => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      call({
        type: PacketType.APPLY_PATCH_START,
        patch,
        tool_name: "apply_patch",
      }),
      call({
        type: PacketType.APPLY_PATCH_END,
        files: [],
        error: "Permission denied",
      }),
      call(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getByText(wholeText(title))).toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

// Renderer contract: the backend renderer starts an edit whose arguments are
// wrong-typed with an empty patch, and ends it with the validation error.
test("an edit with wrong-typed arguments shows only that it failed and why", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      call({
        type: PacketType.APPLY_PATCH_START,
        patch: "",
        tool_name: "edit",
      }),
      call({
        type: PacketType.APPLY_PATCH_END,
        files: [],
        error: "file_path: Input should be a valid string",
      }),
      call(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getByText("Could not edit files")).toBeInTheDocument();
    expect(
      screen.getByText("file_path: Input should be a valid string")
    ).toBeInTheDocument();
    expect(view.container).not.toHaveTextContent("*** Add File:");
    expect(screen.queryByText("Patch")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("parallel edit and write calls render as separate steps", async () => {
  const edited = at({ turn_index: 0, tab_index: 0 });
  const written = at({ turn_index: 0, tab_index: 1 });
  const view = render(
    renderMessage([
      edited({
        type: PacketType.APPLY_PATCH_START,
        patch: PATCH,
        tool_name: "edit",
      }),
      edited(sectionEnd),
      written({
        type: PacketType.APPLY_PATCH_START,
        patch: PATCH,
        tool_name: "write",
      }),
      written(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getAllByText("print('hi')")).toHaveLength(2);
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a patch shows each file's whole diff, blank lines included", async () => {
  const patch = [
    "*** Begin Patch",
    "*** Update File: a.py",
    "@@",
    " one",
    "-two",
    "+TWO",
    "",
    " three",
    "*** End Patch",
  ].join("\n");
  const applied = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      applied({
        type: PacketType.APPLY_PATCH_START,
        patch,
        tool_name: "apply_patch",
      }),
      applied({
        type: PacketType.APPLY_PATCH_END,
        files: [{ path: "a.py", change: "update", move_path: null }],
        error: null,
      }),
      applied(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    // A bare hunk header is dropped; every other line is a row.
    expect(screen.getByText("TWO").closest("tbody")?.children).toHaveLength(5);
    expect(screen.getByText("three")).toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a rejected code mode program stays hidden and its retry shows each tool call", async () => {
  const rejected = at({ turn_index: 0, tab_index: 0 });
  const cell = { turn_index: 1, tab_index: 0 };
  const program = at(cell);
  const command = at({ ...cell, sub_turn_index: 0 });
  const patch = at({ ...cell, sub_turn_index: 1 });
  const view = render(
    renderMessage([
      rejected({ type: PacketType.CODE_MODE_START, code: "await run(]" }),
      rejected({
        type: PacketType.CODE_MODE_DELTA,
        stdout: "",
        status: "failed",
        error:
          "Type check failed; the program did not run.\nerror[invalid-syntax]",
        cell_id: 1,
        observation: 0,
      }),
      rejected(sectionEnd),
      program({ type: PacketType.CODE_MODE_START, code: "await run()" }),
      command({
        type: PacketType.EXEC_COMMAND_START,
        cmd: "pytest",
        workdir: null,
      }),
      command({
        type: PacketType.EXEC_END,
        exit_code: 0,
        completion: "exited",
        session_id: null,
        wall_time_seconds: 2,
        truncated: false,
        output: "3 passed",
        error: null,
      }),
      command(sectionEnd),
      patch({
        type: PacketType.APPLY_PATCH_START,
        patch: PATCH,
        tool_name: "apply_patch",
      }),
      patch({
        type: PacketType.APPLY_PATCH_END,
        files: [{ path: "gone.py", change: "delete", move_path: null }],
        error: null,
      }),
      patch(sectionEnd),
      program({
        type: PacketType.CODE_MODE_DELTA,
        stdout: "",
        status: "completed",
        cell_id: 2,
        observation: 0,
      }),
      program(sectionEnd),
      ...answer(2),
    ])
  );
  try {
    await screen.findByText("Done.");
    await expandTimeline();
    expect(screen.getByText("Ran pytest")).toBeInTheDocument();
    expect(screen.queryByText("The program failed")).not.toBeInTheDocument();
    expect(view.container).not.toHaveTextContent(/invalid-syntax/);
    expect(view.container).toHaveTextContent("$ pytest");
    expect(screen.getByText("3 passed")).toBeInTheDocument();
    expect(view.container).not.toHaveTextContent(/Exit code/);
    expect(screen.getByText(wholeText("Deleted gone.py"))).toBeInTheDocument();
    expect(view.container).toHaveTextContent("a = 2");
    expect(view.container).not.toHaveTextContent(/await run/);
  } finally {
    view.unmount();
  }
});

test("a call that spans two code mode observations shows all its output", async () => {
  const cell = { turn_index: 0, tab_index: 0 };
  const waited = { turn_index: 1, tab_index: 0 };
  const command = (placement: Placement) =>
    at({ ...placement, sub_turn_index: 0 });
  const start: ObjTypes = {
    type: PacketType.EXEC_COMMAND_START,
    cmd: "make build",
    workdir: null,
  };
  const view = render(
    renderMessage([
      at(cell)({ type: PacketType.CODE_MODE_START, code: "await build()" }),
      command(cell)(start),
      command(cell)({ type: PacketType.EXEC_OUTPUT_DELTA, text: "step 1\n" }),
      at(cell)({
        type: PacketType.CODE_MODE_DELTA,
        stdout: "",
        status: "running",
        cell_id: 1,
        observation: 0,
      }),
      at(cell)(sectionEnd),
      // The later observation reports the call again, with only its own
      // deltas; the end carries the whole saved output.
      at(waited)({
        type: PacketType.CODE_MODE_START,
        code: "",
        cell_id: 1,
        observation: 1,
      }),
      command(waited)(start),
      command(waited)({
        type: PacketType.EXEC_OUTPUT_DELTA,
        text: "step 2\n",
      }),
      command(waited)({
        type: PacketType.EXEC_END,
        exit_code: 0,
        completion: "exited",
        session_id: null,
        wall_time_seconds: 40,
        truncated: false,
        output: "step 1\nstep 2\n",
        error: null,
      }),
      command(waited)(sectionEnd),
      at(waited)({
        type: PacketType.CODE_MODE_DELTA,
        stdout: "",
        status: "completed",
        cell_id: 1,
        observation: 1,
      }),
      at(waited)(sectionEnd),
      ...answer(2),
    ])
  );
  try {
    await screen.findByText("Done.");
    await expandTimeline();
    expect(screen.getByText(/step 1\s+step 2/)).toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a session that Ctrl-C ended shows as canceled with its output", async () => {
  const command = at({ turn_index: 0, tab_index: 0 });
  const interrupt = at({ turn_index: 1, tab_index: 0 });
  const view = render(
    renderMessage([
      command({
        type: PacketType.EXEC_COMMAND_START,
        cmd: "sleep 600",
        workdir: null,
      }),
      command({
        type: PacketType.EXEC_END,
        exit_code: null,
        completion: null,
        session_id: "4",
        wall_time_seconds: 0.3,
        truncated: false,
        output: "waiting\n",
        error: null,
      }),
      command(sectionEnd),
      interrupt({
        type: PacketType.WRITE_STDIN_START,
        session_id: "4",
        chars: "\u0003",
      }),
      interrupt({
        type: PacketType.EXEC_END,
        exit_code: null,
        completion: "canceled",
        session_id: null,
        wall_time_seconds: 0.2,
        truncated: false,
        output: "tick\n",
        error: null,
      }),
      interrupt(sectionEnd),
      ...answer(2),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getAllByText("Canceled").length).toBeGreaterThan(0);
    expect(screen.getByText("tick")).toBeInTheDocument();
    expect(
      screen.queryByText("Sent input to session 4")
    ).not.toBeInTheDocument();
    expect(screen.queryByText("Stopped")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a call the user stopped shows as stopped, not as a result", async () => {
  const command = at({ turn_index: 0, tab_index: 0 });
  const patch = at({ turn_index: 1, tab_index: 0 });
  const view = render(
    renderMessage([
      command({
        type: PacketType.EXEC_COMMAND_START,
        cmd: "sleep 600",
        workdir: null,
      }),
      command({ type: PacketType.EXEC_OUTPUT_DELTA, text: "waiting\n" }),
      command(sectionEnd),
      patch({
        type: PacketType.APPLY_PATCH_START,
        patch: PATCH,
        tool_name: "apply_patch",
      }),
      patch(sectionEnd),
      at({ turn_index: 2, tab_index: 0 })({
        type: PacketType.STOP,
        stop_reason: StopReason.USER_CANCELLED,
      }),
    ])
  );
  try {
    await openRun();
    expect(await screen.findAllByText("Stopped")).toHaveLength(2);
    expect(screen.getByText("waiting")).toBeInTheDocument();
    expect(screen.queryByText("Ran sleep")).not.toBeInTheDocument();
    expect(screen.queryByText("No output")).not.toBeInTheDocument();
    expect(screen.queryByText(/Edited/)).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a code mode call that its cell's end cut off shows as stopped", async () => {
  const cell = { turn_index: 0, tab_index: 0 };
  const program = at(cell);
  const command = at({ ...cell, sub_turn_index: 0 });
  const cellPackets = [
    program({ type: PacketType.CODE_MODE_START, code: "await run()" }),
    command({
      type: PacketType.EXEC_COMMAND_START,
      cmd: "sleep 600",
      workdir: null,
    }),
    command({ type: PacketType.EXEC_OUTPUT_DELTA, text: "waiting\n" }),
    program({
      type: PacketType.CODE_MODE_DELTA,
      stdout: "",
      status: "timed_out",
      cell_id: 1,
      observation: 0,
    }),
    program(sectionEnd),
  ];
  const view = render(renderMessage(cellPackets));
  try {
    await openRun();
    expect(await screen.findByText("Stopped")).toBeInTheDocument();
    expect(screen.getByText("waiting")).toBeInTheDocument();
    expect(screen.queryByText("Could not run sleep")).not.toBeInTheDocument();
    expect(screen.queryByText("Ran sleep")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a failed code mode program without calls leaves only the answer", async () => {
  const program = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      program({ type: PacketType.CODE_MODE_START, code: "print(total)" }),
      program({
        type: PacketType.CODE_MODE_DELTA,
        stdout: "",
        status: "failed",
        error: "NameError: name 'total' is not defined",
        cell_id: 1,
        observation: 0,
      }),
      program(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.queryByText("The program failed")).not.toBeInTheDocument();
    expect(screen.queryByText(/NameError/)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^\d+ steps?$/ })
    ).not.toBeInTheDocument();
    expect(screen.queryByText("Thought")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("published files show in the timeline and as download cards after the answer", async () => {
  const first = at({ turn_index: 0, tab_index: 0 });
  const again = at({ turn_index: 1, tab_index: 0 });
  const failed = at({ turn_index: 2, tab_index: 0 });
  const report = (file_id: string, title: string | null, version: number) => ({
    file_id,
    name: "report.csv",
    title,
    path: "/home/onyx/workspaces/abc/out/report.csv",
    display_path: "out/report.csv",
    size: 2048,
    mime_type: "text/csv",
    artifact_id: "artifact-report",
    version,
    thumbnail_file_id: null,
    chat_id: null,
  });
  const view = render(
    renderMessage([
      first({
        type: PacketType.PUBLISH_FILES_START,
        files: [{ path: "out/report.csv", title: "Q3 report" }],
        description: "The quarterly numbers",
      }),
      first({
        type: PacketType.PUBLISH_FILES_END,
        // The card shows the title without its bidi controls.
        files: [report("file-1", "\u202EQ3 report", 1)],
        error: null,
      }),
      first(sectionEnd),
      again({
        type: PacketType.PUBLISH_FILES_START,
        files: [{ path: "out/report.csv", title: "  " }],
        description: null,
      }),
      again({
        type: PacketType.PUBLISH_FILES_END,
        files: [report("file-2", "  ", 2)],
        error: null,
      }),
      again(sectionEnd),
      failed({
        type: PacketType.PUBLISH_FILES_START,
        files: [{ path: "missing.pdf", title: null }],
        description: null,
      }),
      failed({
        type: PacketType.PUBLISH_FILES_END,
        files: [],
        error: "missing.pdf is not a file",
      }),
      failed(sectionEnd),
      ...answer(3),
    ])
  );
  try {
    const cards = await screen.findAllByRole("button", {
      name: "Preview report.csv",
    });
    expect(cards).toHaveLength(2);
    expect(within(cards[0]!).getByText("Q3 report")).toBeInTheDocument();
    expect(within(cards[1]!).getByText("report.csv")).toBeInTheDocument();
    expect(screen.getAllByText(/^CSV · /)).toHaveLength(2);
    expect(
      screen
        .getAllByRole("link", { name: "Download" })
        .map((link) => link.getAttribute("href"))
    ).toEqual(["/api/chat/file/file-1", "/api/chat/file/file-2"]);

    await expandTimeline();
    expect(
      screen.getByText(wholeText("Published Q3 report"))
    ).toBeInTheDocument();
    expect(
      screen.getByText(wholeText("Published report.csv"))
    ).toBeInTheDocument();
    expect(screen.getByText("The quarterly numbers")).toBeInTheDocument();
    expect(screen.getAllByText("Q3 report")).toHaveLength(3);
    expect(screen.getAllByText("report.csv")).toHaveLength(3);
    const failedTitle = screen.getByText(
      wholeText("Could not publish missing.pdf")
    );
    expectFailedWord(failedTitle);
    expect(screen.getByText("missing.pdf is not a file")).toBeInTheDocument();
    expect(screen.getAllByText("missing.pdf")).toHaveLength(2);
  } finally {
    view.unmount();
  }
});

test("a publishing call with invalid arguments still shows its step and error", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      call({
        type: PacketType.PUBLISH_FILES_START,
        files: [],
        description: null,
      }),
      call({
        type: PacketType.PUBLISH_FILES_END,
        files: [],
        error: "files: field required",
      }),
      call(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getByText("Could not publish files")).toBeInTheDocument();
    expect(screen.getByText("files: field required")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^Preview / })
    ).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a Ctrl+C that stops a running process is not a failure", async () => {
  const stop = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      stop({
        type: PacketType.WRITE_STDIN_START,
        session_id: "4",
        chars: "\u0003",
      }),
      stop({
        type: PacketType.EXEC_END,
        exit_code: 130,
        completion: "exited",
        session_id: null,
        wall_time_seconds: 0.2,
        truncated: false,
        output: "^C\n",
        error: null,
      }),
      stop(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    const title = screen.getByText("Interrupted session 4");
    expect(title.closest(".opal-line")).not.toHaveAttribute(
      "data-opal-line-status",
      "error"
    );
    expect(view.container).not.toHaveTextContent("Exit code 130");
  } finally {
    view.unmount();
  }
});

test("input that ends the command with a failure names it in its title", async () => {
  const input = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      input({
        type: PacketType.WRITE_STDIN_START,
        session_id: "4",
        chars: "exit 1\n",
      }),
      input({
        type: PacketType.EXEC_END,
        exit_code: 1,
        completion: "exited",
        session_id: null,
        wall_time_seconds: 0.2,
        truncated: false,
        output: "",
        error: null,
      }),
      input(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    const title = screen.getByText("Command exited with code 1");
    expectFailedWord(title);
    expect(view.container).not.toHaveTextContent("Sent input to session 4");
  } finally {
    view.unmount();
  }
});

test("a deleted file's panel names the operation", async () => {
  const applied = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      applied({
        type: PacketType.APPLY_PATCH_START,
        patch: "*** Begin Patch\n*** Delete File: gone.py\n*** End Patch",
        tool_name: "apply_patch",
      }),
      applied({
        type: PacketType.APPLY_PATCH_END,
        files: [{ path: "gone.py", change: "delete", move_path: null }],
        error: null,
      }),
      applied(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getByText(wholeText("Deleted gone.py"))).toBeInTheDocument();
    expect(screen.getAllByText("gone.py")).toHaveLength(2);
    expect(screen.getByText("Delete file")).toBeInTheDocument();
    expect(view.container).not.toHaveTextContent(/D gone\.py/);
  } finally {
    view.unmount();
  }
});

test("an empty new file's panel says it is empty", async () => {
  const applied = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      applied({
        type: PacketType.APPLY_PATCH_START,
        patch: "*** Begin Patch\n*** Add File: empty.txt\n*** End Patch",
        tool_name: "apply_patch",
      }),
      applied({
        type: PacketType.APPLY_PATCH_END,
        files: [{ path: "empty.txt", change: "add", move_path: null }],
        error: null,
      }),
      applied(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(
      screen.getByText(wholeText("Created empty.txt"))
    ).toBeInTheDocument();
    expect(screen.getAllByText("empty.txt")).toHaveLength(2);
    expect(screen.getByText("Empty file")).toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("files the preview did not read show in the changed-files list", async () => {
  const applied = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    renderMessage([
      applied({
        type: PacketType.APPLY_PATCH_START,
        patch:
          "*** Begin Patch\n*** Add File: a.txt\n+one\n  *** Add File: b.txt\n+two\n*** End Patch",
        tool_name: "apply_patch",
      }),
      applied({
        type: PacketType.APPLY_PATCH_END,
        files: [
          { path: "a.txt", change: "add", move_path: null },
          { path: "b.txt", change: "add", move_path: null },
        ],
        error: null,
      }),
      applied(sectionEnd),
      ...answer(1),
    ])
  );
  try {
    await expandTimeline();
    expect(view.container).toHaveTextContent("A b.txt");
  } finally {
    view.unmount();
  }
});

test("a patch on one file names it when it moved and when it failed", async () => {
  const moved = at({ turn_index: 0, tab_index: 0 });
  const rejected = at({ turn_index: 1, tab_index: 0 });
  const patch = [
    "*** Begin Patch",
    "*** Update File: old.py",
    "*** Move to: moved.py",
    "@@",
    "-a = 1",
    "+a = 2",
    "*** End Patch",
  ].join("\n");
  const view = render(
    renderMessage([
      moved({
        type: PacketType.APPLY_PATCH_START,
        patch,
        tool_name: "apply_patch",
      }),
      moved({
        type: PacketType.APPLY_PATCH_END,
        files: [{ path: "old.py", change: "update", move_path: "moved.py" }],
        error: null,
      }),
      moved(sectionEnd),
      rejected({
        type: PacketType.APPLY_PATCH_START,
        patch,
        tool_name: "apply_patch",
      }),
      rejected({
        type: PacketType.APPLY_PATCH_END,
        files: [],
        error: "Failed to find expected lines in old.py",
      }),
      rejected(sectionEnd),
      ...answer(2),
    ])
  );
  try {
    await expandTimeline();
    expect(screen.getByText(wholeText("Edited moved.py"))).toBeInTheDocument();
    // A failed patch names the file it could not change.
    expectFailedWord(screen.getByText(wholeText("Could not edit old.py")));
  } finally {
    view.unmount();
  }
});

test("a publishing call names its one file while it runs and counts many", async () => {
  const many = at({ turn_index: 0, tab_index: 0 });
  const one = at({ turn_index: 1, tab_index: 0 });
  const published = (name: string) => ({
    file_id: `file-${name}`,
    name,
    title: null,
    path: `/home/onyx/workspaces/abc/${name}`,
    display_path: name,
    size: 10,
    mime_type: "text/csv",
    artifact_id: `artifact-${name}`,
    version: 1,
    thumbnail_file_id: null,
    chat_id: null,
  });
  const view = render(
    renderMessage([
      many({
        type: PacketType.PUBLISH_FILES_START,
        files: [
          { path: "a.csv", title: null },
          { path: "b.csv", title: null },
        ],
        description: null,
      }),
      many({
        type: PacketType.PUBLISH_FILES_END,
        files: [published("a.csv"), published("b.csv")],
        error: null,
      }),
      many(sectionEnd),
      one({
        type: PacketType.PUBLISH_FILES_START,
        files: [{ path: "out/chart.png", title: "Sales *by* region" }],
        description: null,
      }),
    ])
  );
  try {
    await openRun();
    expect(
      (await screen.findAllByText(wholeText("Publishing Sales *by* region...")))
        .length
    ).toBeGreaterThan(0);
    expect(screen.getByText("Published 2 files")).toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a save that makes no new version says so, live and replayed", async () => {
  const replace = at({ turn_index: 0, tab_index: 0 });
  const write = at({ turn_index: 1, tab_index: 0 });
  const view = render(
    renderMessage([
      replace({
        type: PacketType.PUBLISH_FILES_START,
        files: [{ path: "notes.md", title: null }],
        description: null,
      }),
      replace({ type: PacketType.PUBLISH_FILES_END, files: [], error: null }),
      replace(sectionEnd),
      write({
        type: PacketType.TOOL_CALL_ARGUMENT_DELTA,
        tool_type: LIBRARY_WRITE_TOOL_TYPE,
        tool_id: "",
        argument_deltas: { file: "artifact-1", content: "# Notes" },
      }),
      write({
        type: PacketType.PUBLISH_FILES_START,
        files: [],
        description: null,
      }),
      write({ type: PacketType.PUBLISH_FILES_END, files: [], error: null }),
      write(sectionEnd),
      ...answer(2),
    ])
  );
  try {
    await expandTimeline();
    expect(
      screen.getByText(wholeText("notes.md is unchanged"))
    ).toBeInTheDocument();
    expect(screen.getByText("Nothing new to save")).toBeInTheDocument();
    expect(screen.queryByText("Stopped")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a named command says how it was stopped, and a canceled one is no failure", async () => {
  const end = {
    type: PacketType.EXEC_END,
    exit_code: null,
    session_id: null,
    wall_time_seconds: 0.2,
    truncated: false,
    output: "",
    error: null,
  } as const;
  const run = (turn_index: number, cmd: string): Packet =>
    at({ turn_index, tab_index: 0 })({
      type: PacketType.EXEC_COMMAND_START,
      cmd,
      workdir: null,
    });
  const ended = (
    turn_index: number,
    completion: "signaled" | "deadline_exceeded" | "canceled"
  ): Packet[] => {
    const call = at({ turn_index, tab_index: 0 });
    return [call({ ...end, completion }), call(sectionEnd)];
  };
  const view = render(
    renderMessage([
      run(0, "npm test"),
      ...ended(0, "signaled"),
      run(1, "pytest -q"),
      ...ended(1, "deadline_exceeded"),
      run(2, "make build"),
      ...ended(2, "canceled"),
      ...answer(3),
    ])
  );
  try {
    await expandTimeline();
    expectFailedWord(screen.getByText("npm was stopped by a signal"));
    expectFailedWord(screen.getByText("pytest was stopped at its time limit"));
    expect(screen.queryByText("Stopped by a signal")).not.toBeInTheDocument();
    const canceled = screen.getAllByText("Canceled")[0]!;
    expect(
      within(canceled.closest<HTMLElement>(".opal-line")!).queryByText("Failed")
    ).not.toBeInTheDocument();
    expect(screen.queryByText("Ran make")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a failed write names its file, and a failed publish of many files does not", async () => {
  const write = at({ turn_index: 0, tab_index: 0 });
  const publish = at({ turn_index: 1, tab_index: 0 });
  const view = render(
    renderMessage([
      write({
        type: PacketType.APPLY_PATCH_START,
        patch:
          "*** Begin Patch\n*** Add File: notes.md\n+# Notes\n*** End Patch",
        tool_name: "write",
      }),
      write({
        type: PacketType.APPLY_PATCH_END,
        files: [],
        error: "Permission denied",
      }),
      write(sectionEnd),
      publish({
        type: PacketType.PUBLISH_FILES_START,
        files: [
          { path: "a.csv", title: null },
          { path: "b.csv", title: null },
        ],
        description: null,
      }),
      publish({
        type: PacketType.PUBLISH_FILES_END,
        files: [],
        error: "b.csv is not a file",
      }),
      publish(sectionEnd),
      ...answer(2),
    ])
  );
  try {
    await expandTimeline();
    expectFailedWord(screen.getByText(wholeText("Could not write notes.md")));
    expectFailedWord(screen.getByText("Could not publish files"));
  } finally {
    view.unmount();
  }
});

test("a Korean title keeps a name that ends in punctuation bold", async () => {
  const call = at({ turn_index: 0, tab_index: 0 });
  const view = render(
    <NextIntlClientProvider locale="ko" messages={koreanMessages}>
      {renderMessage([
        call({
          type: PacketType.PUBLISH_FILES_START,
          files: [{ path: "q3.pdf", title: "Q3 (draft)" }],
          description: null,
        }),
        call({
          type: PacketType.PUBLISH_FILES_END,
          files: [],
          error: "q3.pdf is not a file",
        }),
        call(sectionEnd),
        ...answer(1),
      ])}
    </NextIntlClientProvider>
  );
  try {
    const name = await screen.findByText("Q3 (draft)", { selector: "strong" });
    expect(name.closest(".opal-line")).toHaveTextContent("게시할 수 없음");
    expect(view.container).not.toHaveTextContent("**");
  } finally {
    view.unmount();
  }
});
