import { render, screen } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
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

// The title of a finished step, as RunStep picks it.
function renderTitle(packets: MemoryToolPacket[]) {
  render(
    <MemoryToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={() => {}}
      renderType={RenderType.COMPACT}
      animate={false}
      stopPacketSeen={false}
    >
      {(steps) => (
        <>{toPlainString(steps[0]?.doneStatus ?? steps[0]?.status ?? "")}</>
      )}
    </MemoryToolRenderer>
  );
}

test.each<{ end: End; title: string }>([
  { end: "running", title: "Updating memory..." },
  { end: "add", title: "Added to memory" },
  { end: "update", title: "Updated memory" },
  // Rejected (an incognito chat, a failed write) or stopped: nothing saved.
  { end: "ended", title: "Memory not updated" },
  { end: "error", title: "Could not update memory" },
])("a $end memory call is titled $title", ({ end, title }) => {
  renderTitle(call(end));
  expect(screen.getByText(title)).toBeInTheDocument();
});
