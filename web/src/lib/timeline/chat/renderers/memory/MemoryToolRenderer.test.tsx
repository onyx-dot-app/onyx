import { render, screen } from "@tests/setup/test-utils";
import { RunStep } from "@/lib/timeline/components/RunStep";
import type { TimelineEntryStatus } from "@/lib/timeline/types";
import {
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
        removed: null,
        added: "- Prefers short answers",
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
  { end: "running", title: "Updating MEMORY.md" },
  { end: "saved", title: "Updated MEMORY.md" },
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
  expect(screen.getByText("Updating MEMORY.md")).toBeInTheDocument();
});

test("a saved change links to its whole file", () => {
  render(
    <MemoryToolRenderer
      packets={call("saved")}
      nestedCalls={[]}
      state={{}}
      onComplete={() => {}}
      renderType={RenderType.COMPACT}
      animate={false}
      stopPacketSeen
    >
      {(steps) => <>{steps[0]?.content}</>}
    </MemoryToolRenderer>
  );
  expect(
    screen.getByRole("button", { name: "Open MEMORY.md" })
  ).toBeInTheDocument();
});
