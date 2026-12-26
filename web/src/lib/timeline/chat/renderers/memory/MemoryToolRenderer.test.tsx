import { render, screen } from "@tests/setup/test-utils";
import { RunStep } from "@/lib/timeline/components/RunStep";
import type { TimelineEntryStatus } from "@/lib/timeline/types";
import {
  MemoryCommand,
  MemoryToolPacket,
  PacketType,
} from "@/app/app/services/streamingModels";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { MemoryToolRenderer } from "@/lib/timeline/chat/renderers/memory/MemoryToolRenderer";

const placement = { turn_index: 0, tab_index: 0 };

type End = "running" | "saved" | "ended" | "error";

function call(end: End): MemoryToolPacket[] {
  const packets: MemoryToolPacket[] = [
    {
      placement,
      obj: {
        type: PacketType.MEMORY_TOOL_START,
        command: "append",
        path: "MEMORY.md",
      },
    },
  ];
  if (end === "saved")
    packets.push({
      placement,
      obj: {
        type: PacketType.MEMORY_TOOL_DELTA,
        command: "append",
        path: "MEMORY.md",
      },
    });
  if (end === "error")
    packets.push({ placement, obj: { type: PacketType.ERROR } });
  if (end !== "running")
    packets.push({ placement, obj: { type: PacketType.SECTION_END } });
  return packets;
}

// The step's row, as the timeline composes it for a step with that status.
function renderRow(packets: MemoryToolPacket[], status: TimelineEntryStatus) {
  render(
    <MemoryToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={() => {}}
      renderType={RenderType.COMPACT}
      animate={false}
      stopPacketSeen={status !== "streaming"}
    >
      {(steps) => (
        <RunStep
          status={status}
          title={steps[0]?.status ?? undefined}
          doneTitle={steps[0]?.doneStatus ?? undefined}
        />
      )}
    </MemoryToolRenderer>
  );
}

test.each<{ end: End; title: string }>([
  { end: "running", title: "Updating memory" },
  { end: "saved", title: "Updated memory" },
  // Rejected (a stale write, an incognito chat) or failed: nothing saved.
  { end: "ended", title: "Memory not saved" },
  { end: "error", title: "Memory not saved" },
])("a $end memory call is titled $title", ({ end, title }) => {
  const status =
    end === "running" ? "streaming" : end === "error" ? "error" : "done";
  renderRow(call(end), status);
  expect(screen.getByText(title)).toBeInTheDocument();
});

test("a memory call the stream left open is not titled as updated", () => {
  renderRow(call("running"), "done");
  expect(screen.getByText("Memory not saved")).toBeInTheDocument();
});

test("a memory call the user stopped keeps its running title", () => {
  renderRow(call("running"), "stopped");
  expect(screen.getByText("Updating memory")).toBeInTheDocument();
});

function savedCall(
  command: MemoryCommand,
  path: string | null,
  changed?: boolean
): MemoryToolPacket[] {
  return [
    { placement, obj: { type: PacketType.MEMORY_TOOL_START, command, path } },
    {
      placement,
      obj: {
        type: PacketType.MEMORY_TOOL_DELTA,
        command,
        path,
        changed,
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
}

// The step as the timeline shows it: its title, header accessory and body.
function renderStep(packets: MemoryToolPacket[]) {
  render(
    <MemoryToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={() => {}}
      renderType={RenderType.COMPACT}
      animate={false}
      stopPacketSeen
    >
      {(steps) => (
        <>
          <RunStep
            status="done"
            title={steps[0]?.status ?? undefined}
            doneTitle={steps[0]?.doneStatus ?? undefined}
            headerAccessory={steps[0]?.headerAccessory}
          />
          <div data-testid="body">{steps[0]?.content}</div>
        </>
      )}
    </MemoryToolRenderer>
  );
}

test.each<{
  command: MemoryCommand;
  path: string | null;
  title: string;
}>([
  {
    command: "view",
    path: "projects/onyx.md",
    title: "Checked memory",
  },
  { command: "view", path: null, title: "Checked memory" },
  { command: "list", path: null, title: "Checked memory" },
  { command: "read", path: "projects/onyx.md", title: "Checked memory" },
  { command: "write", path: "projects/onyx.md", title: "Updated memory" },
  { command: "remember", path: "MEMORY.md", title: "Updated memory" },
  {
    command: "insert",
    path: "projects/onyx.md",
    title: "Updated memory",
  },
  {
    command: "rename",
    path: "trips/italy.md",
    title: "Updated memory",
  },
  {
    command: "delete",
    path: "projects/onyx.md",
    title: "Updated memory",
  },
])(
  "a done $command step is titled $title without a file or a diff",
  ({ command, path, title }) => {
    renderStep(savedCall(command, path));
    expect(screen.getByText(title)).toBeInTheDocument();
    expect(screen.queryByText(/\.md/)).not.toBeInTheDocument();
    expect(screen.getByTestId("body")).toBeEmptyDOMElement();
    // The step opens the memory window, to see what it read or changed.
    expect(
      screen.getByRole("button", { name: "View memory" })
    ).toBeInTheDocument();
  }
);

test.each<{ changed: boolean; title: string }>([
  { changed: true, title: "Updated memory" },
  // A bio call that found the fact already saved changed nothing.
  { changed: false, title: "Checked memory" },
])("a done call that reports changed=$changed is titled $title", (c) => {
  renderStep(savedCall("remember", null, c.changed));
  expect(screen.getByText(c.title)).toBeInTheDocument();
});

test("a running read is titled without its file", () => {
  renderRow(
    [
      {
        placement,
        obj: {
          type: PacketType.MEMORY_TOOL_START,
          command: "view",
          path: "projects/onyx.md",
        },
      },
    ],
    "streaming"
  );
  expect(screen.getByText("Checking memory")).toBeInTheDocument();
});

test("a read that ends without a result says memory was not checked", () => {
  renderStep([
    {
      placement,
      obj: {
        type: PacketType.MEMORY_TOOL_START,
        command: "view",
        path: "gone.md",
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ]);
  expect(screen.getByText("Could not check memory")).toBeInTheDocument();
  expect(screen.queryByText("Checked memory")).not.toBeInTheDocument();
});

test("a failed write offers no memory window", () => {
  renderStep(call("ended"));
  expect(screen.getByText("Memory not saved")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "View memory" })
  ).not.toBeInTheDocument();
});

test.each<{ command: MemoryCommand; done: string }>([
  { command: "recent_chats", done: "Checked recent chats" },
  { command: "read_chat", done: "Read a past chat" },
])("a $command step reads chats, not memory", ({ command, done }) => {
  renderStep(savedCall(command, null));
  expect(screen.getByText(done)).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "View memory" })
  ).not.toBeInTheDocument();
});

test.each<{ command: MemoryCommand; failed: string }>([
  { command: "recent_chats", failed: "Could not check recent chats" },
  { command: "read_chat", failed: "Could not read the past chat" },
])("a $command step without a result says it failed", ({ command, failed }) => {
  renderStep([
    { placement, obj: { type: PacketType.MEMORY_TOOL_START, command } },
    { placement, obj: { type: PacketType.SECTION_END } },
  ]);
  expect(screen.getByText(failed)).toBeInTheDocument();
});

test.each<{ command: MemoryCommand; title: string }>([
  { command: "search_chats", title: "Searched past chats for “bees”" },
  { command: "search_past_chats", title: "Searched past chats for “bees”" },
  {
    command: "search_personal_context",
    title: "Searched memory and past chats for “bees”",
  },
])("a $command step names its query", ({ command, title }) => {
  renderStep([
    {
      placement,
      obj: { type: PacketType.MEMORY_TOOL_START, command, query: "bees" },
    },
    {
      placement,
      obj: {
        type: PacketType.MEMORY_TOOL_DELTA,
        command,
        path: null,
        query: "bees",
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ]);
  expect(screen.getByText(title)).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "View memory" })
  ).not.toBeInTheDocument();
});
