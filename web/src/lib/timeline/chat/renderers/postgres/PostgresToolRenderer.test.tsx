import { render, screen } from "@tests/setup/test-utils";
import { RunStep } from "@/lib/timeline/components/RunStep";
import type { TimelineEntryStatus } from "@/lib/timeline/types";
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

// The step's row, as the timeline composes it for a step with that status.
function renderRow(packets: PostgresToolPacket[], status: TimelineEntryStatus) {
  render(
    <PostgresToolRenderer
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
  const status =
    end === "running" ? "streaming" : end === "error" ? "error" : "done";
  renderRow(call({ table }, end), status);
  expect(screen.getByText(title)).toBeInTheDocument();
});

test("a query the stream left open is not titled as still querying", () => {
  renderRow(call({ table: "document" }, "running"), "done");
  expect(screen.getByText("Queried knowledge base")).toBeInTheDocument();
});

test("a query the user stopped keeps its running title", () => {
  renderRow(call({ table: "document" }, "running"), "stopped");
  expect(screen.getByText("Querying knowledge base...")).toBeInTheDocument();
});

test.each([
  ["shows its error", "'limit' must be an integer."],
  ["has no text when the backend withholds it", ""],
])("a failed query is titled as failed and %s", (_, error) => {
  const packets: PostgresToolPacket[] = [
    {
      placement,
      obj: {
        type: PacketType.POSTGRES_TOOL_START,
        query: { table: "document" },
      },
    },
    {
      placement,
      obj: { type: PacketType.POSTGRES_TOOL_DOCUMENTS, documents: [], error },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
  render(
    <PostgresToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={() => {}}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen
    >
      {(steps) => (
        <>
          <RunStep
            status="error"
            title={steps[0]?.status ?? undefined}
            doneTitle={steps[0]?.doneStatus ?? undefined}
          />
          {steps[0]?.content}
        </>
      )}
    </PostgresToolRenderer>
  );
  expect(
    screen.getByText("Could not query knowledge base")
  ).toBeInTheDocument();
  if (error) expect(screen.getByText(error)).toBeInTheDocument();
  expect(screen.queryByText("Documents read")).not.toBeInTheDocument();
});
