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

type End = "running" | "add" | "update" | "ended" | "error";

function call(end: End): MemoryToolPacket[] {
  const packets: MemoryToolPacket[] = [
    { placement, obj: { type: PacketType.MEMORY_TOOL_START } },
  ];
  if (end === "add" || end === "update")
    packets.push({
      placement,
      obj: {
        type: PacketType.MEMORY_TOOL_DELTA,
        memory_text: "Prefers short answers",
        operation: end,
        memory_id: 7,
        index: end === "update" ? 0 : null,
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
  { end: "running", title: "Updating memory..." },
  // The step's tag tells an add from an update.
  { end: "add", title: "Updated memory" },
  { end: "update", title: "Updated memory" },
  // Rejected (an incognito chat, a failed write) or stopped: nothing saved.
  { end: "ended", title: "Memory not updated" },
  { end: "error", title: "Could not update memory" },
])("a $end memory call is titled $title", ({ end, title }) => {
  const status =
    end === "running" ? "streaming" : end === "error" ? "error" : "done";
  renderRow(call(end), status);
  expect(screen.getByText(title)).toBeInTheDocument();
});

test("a memory call the stream left open is not titled as still updating", () => {
  renderRow(call("running"), "done");
  expect(screen.getByText("Memory not updated")).toBeInTheDocument();
});

test("a memory call the user stopped keeps its running title", () => {
  renderRow(call("running"), "stopped");
  expect(screen.getByText("Updating memory...")).toBeInTheDocument();
});
