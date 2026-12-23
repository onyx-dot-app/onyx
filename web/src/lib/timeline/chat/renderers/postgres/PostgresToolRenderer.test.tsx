import { SWRConfig } from "swr";
import { render, screen } from "@tests/setup/test-utils";
import { SWR_KEYS } from "@/lib/swr-keys";
import { RunStep } from "@/lib/timeline/components/RunStep";
import type { TimelineEntryStatus } from "@/lib/timeline/types";
import {
  Packet,
  PacketType,
  PostgresToolPacket,
  PostgresToolQuery,
} from "@/app/app/services/streamingModels";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { PostgresToolRenderer } from "@/lib/timeline/chat/renderers/postgres/PostgresToolRenderer";
import {
  groupPostgresSteps,
  TransformedStep,
} from "@/lib/timeline/chat/transformers";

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

function postgresStep(
  turnIndex: number,
  query: PostgresToolQuery,
  end: End = "done",
  packetTurnIndex = turnIndex
): TransformedStep {
  const stepPlacement = { turn_index: packetTurnIndex, tab_index: 0 };
  const packets: Packet[] = [
    {
      placement: stepPlacement,
      obj: { type: PacketType.POSTGRES_TOOL_START, query },
    },
  ];
  if (end === "error") {
    packets.push({
      placement: stepPlacement,
      obj: { type: PacketType.ERROR },
    });
  }
  if (end !== "running") {
    packets.push({
      placement: stepPlacement,
      obj: { type: PacketType.SECTION_END },
    });
  }
  return {
    key: `${turnIndex}-0`,
    groupKey: `${turnIndex}-0`,
    turnIndex,
    tabIndex: 0,
    packets,
    nestedCalls: [],
    streamPackets: packets,
    codeMode: null,
  };
}

test("groupPostgresSteps merges consecutive calls against the same table and keeps placements distinct", () => {
  const nonPostgres: TransformedStep = {
    key: "2-0",
    groupKey: "2-0",
    turnIndex: 2,
    tabIndex: 0,
    packets: [
      {
        placement: { turn_index: 2, tab_index: 0 },
        obj: { type: PacketType.REASONING_START },
      },
    ],
    nestedCalls: [],
    streamPackets: [],
    codeMode: null,
  };

  // Code mode nested calls can share the parent cell's packet placement;
  // groupPostgresSteps assigns each step's own turnIndex so calls stay distinct.
  const doc1 = postgresStep(0, { table: "document", count: true }, "done", 0);
  const doc2 = postgresStep(1, { table: "document", count: true }, "done", 0);
  const folder1 = postgresStep(2, { table: "hierarchy_node" });
  const msg1 = postgresStep(3, { table: "chat_message" });
  const msg2 = postgresStep(4, { table: "chat_message" });
  const sess1 = postgresStep(5, { table: "chat_session" });
  const noTable = postgresStep(6, {});

  const grouped = groupPostgresSteps([
    doc1,
    doc2,
    nonPostgres,
    msg1,
    msg2,
    sess1,
  ]);
  expect(grouped).toHaveLength(4);
  // Keeps the first step's key stable when another call joins.
  expect(grouped[0]?.key).toBe("0-0");
  expect(
    grouped[0]?.packets
      .filter((p) => p.obj.type === PacketType.POSTGRES_TOOL_START)
      .map((p) => p.placement.turn_index)
  ).toEqual([0, 1]);
  expect(grouped[1]).toBe(nonPostgres);
  expect(grouped[2]?.key).toBe("3-0");
  expect(grouped[3]).toBe(sess1);

  // A lone call keeps its own step untouched.
  expect(groupPostgresSteps([doc1])).toEqual([doc1]);
  // Different tables never merge into one step.
  expect(groupPostgresSteps([doc1, folder1])).toEqual([doc1, folder1]);
  expect(groupPostgresSteps([msg1, sess1])).toEqual([msg1, sess1]);
  // Queries without a table name do not merge.
  expect(groupPostgresSteps([noTable, noTable])).toEqual([noTable, noTable]);
});

test("grouped postgres calls show the count in the title and deduplicate shared chips", () => {
  const grouped = groupPostgresSteps([
    postgresStep(0, {
      table: "document",
      updated_after: "2026-07-02",
      updated_before: "2026-07-03",
      count: true,
    }),
    postgresStep(1, {
      table: "document",
      updated_after: "2026-07-03",
      updated_before: "2026-07-04",
      count: true,
    }),
    postgresStep(2, {
      table: "document",
      updated_after: "2026-07-04",
      updated_before: "2026-07-05",
      count: true,
    }),
  ]);
  const packets = grouped[0]!.packets as PostgresToolPacket[];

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
            status="done"
            title={steps[0]?.status ?? undefined}
            doneTitle={steps[0]?.doneStatus ?? undefined}
          />
          {steps[0]?.content}
        </>
      )}
    </PostgresToolRenderer>
  );

  expect(screen.getByText("Queried knowledge base (3)")).toBeInTheDocument();
  expect(screen.getAllByText("Documents")).toHaveLength(1);
  expect(screen.getAllByText("Count")).toHaveLength(1);
  expect(screen.getByText("+2 more")).toBeInTheDocument();
});

test("grouped postgres calls keep running title until every call ends", () => {
  const grouped = groupPostgresSteps([
    postgresStep(0, { table: "document", count: true }, "done"),
    postgresStep(1, { table: "document", count: true }, "running"),
  ]);
  renderRow(grouped[0]!.packets as PostgresToolPacket[], "streaming");
  expect(
    screen.getByText("Querying knowledge base (2)...")
  ).toBeInTheDocument();
});

test("grouped folder title applies only to the query matching that single folder", () => {
  const grouped = groupPostgresSteps([
    postgresStep(0, { table: "document", parent_hierarchy_node_id: 42 }),
    postgresStep(1, { table: "document", parent_hierarchy_node_id: [42, 99] }),
  ]);
  const packets = grouped[0]!.packets as PostgresToolPacket[];

  render(
    <SWRConfig
      value={{
        provider: () => new Map(),
        fallback: {
          [SWR_KEYS.hierarchyNode(42)]: { title: "Engineering" },
        },
      }}
    >
      <PostgresToolRenderer
        packets={packets}
        nestedCalls={[]}
        state={{}}
        onComplete={() => {}}
        renderType={RenderType.FULL}
        animate={false}
        stopPacketSeen
      >
        {(steps) => <>{steps[0]?.content}</>}
      </PostgresToolRenderer>
    </SWRConfig>
  );

  expect(screen.getByText("In folder Engineering")).toBeInTheDocument();
  expect(screen.getByText("In folder 42 or 99")).toBeInTheDocument();
});

test("a failed listing alongside a succeeded count does not show an empty results state", () => {
  const countStep = postgresStep(0, { table: "document", count: true }, "done");
  const failedListing: TransformedStep = {
    key: "1-0",
    groupKey: "1-0",
    turnIndex: 1,
    tabIndex: 0,
    packets: [
      {
        placement: { turn_index: 1, tab_index: 0 },
        obj: {
          type: PacketType.POSTGRES_TOOL_START,
          query: { table: "document", title_contains: "roadmap" },
        },
      },
      {
        placement: { turn_index: 1, tab_index: 0 },
        obj: {
          type: PacketType.POSTGRES_TOOL_DOCUMENTS,
          documents: [],
          error: "",
        },
      },
      {
        placement: { turn_index: 1, tab_index: 0 },
        obj: { type: PacketType.SECTION_END },
      },
    ],
    nestedCalls: [],
    streamPackets: [],
    codeMode: null,
  };
  const grouped = groupPostgresSteps([countStep, failedListing]);
  const packets = grouped[0]!.packets as PostgresToolPacket[];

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
    screen.getByText("Could not query knowledge base (2)")
  ).toBeInTheDocument();
  expect(screen.queryByText(/No results/i)).not.toBeInTheDocument();
});
