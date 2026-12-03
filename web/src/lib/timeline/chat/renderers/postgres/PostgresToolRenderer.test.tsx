import { render, screen } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import {
  PacketType,
  PostgresToolPacket,
  PostgresToolQuery,
} from "@/app/app/services/streamingModels";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { PostgresToolRenderer } from "@/lib/timeline/chat/renderers/postgres/PostgresToolRenderer";

const placement = { turn_index: 0, tab_index: 0 };

type End = "running" | "done" | "error";

function call(query: PostgresToolQuery, end: End): PostgresToolPacket[] {
  const packets: PostgresToolPacket[] = [
    { placement, obj: { type: PacketType.POSTGRES_TOOL_START, query } },
  ];
  if (end === "error")
    packets.push({ placement, obj: { type: PacketType.ERROR } });
  if (end !== "running")
    packets.push({ placement, obj: { type: PacketType.SECTION_END } });
  return packets;
}

// The title of a finished step, as RunStep picks it.
function renderTitle(packets: PostgresToolPacket[]) {
  render(
    <PostgresToolRenderer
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
    </PostgresToolRenderer>
  );
}

test.each<{ table: string; end: End; title: string }>([
  { table: "document", end: "running", title: "Querying knowledge base..." },
  { table: "document", end: "done", title: "Queried knowledge base" },
  { table: "document", end: "error", title: "Could not query knowledge base" },
  { table: "hierarchy_node", end: "done", title: "Queried knowledge base" },
  { table: "chat_message", end: "running", title: "Searching chat history..." },
  { table: "chat_session", end: "done", title: "Searched chat history" },
  { table: "search_doc", end: "done", title: "Searched chat history" },
  {
    table: "chat_message",
    end: "error",
    title: "Could not search chat history",
  },
])("a $end query of $table is titled $title", ({ table, end, title }) => {
  renderTitle(call({ table }, end));
  expect(screen.getByText(title)).toBeInTheDocument();
});
