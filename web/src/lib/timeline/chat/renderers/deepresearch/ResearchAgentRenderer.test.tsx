import { render, screen } from "@tests/setup/test-utils";
import { ResearchAgentRenderer } from "@/lib/timeline/chat/renderers/deepresearch/ResearchAgentRenderer";
import {
  FullChatState,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import {
  type Packet,
  PacketType,
  ResearchAgentPacket,
  StopReason,
} from "@/app/app/services/streamingModels";
import type { NestedCall } from "@/lib/timeline/chat/packetHelpers";
import type { RunStepProps } from "@/lib/timeline/components/RunStep";

// Each row shows its status as text, so a test reads how a row ended.
jest.mock("@/lib/timeline/components/RunStep", () => ({
  RunStep: ({ status, title, neutralTitle, body }: RunStepProps) => (
    <article
      aria-label={String(
        (status === "waiting" || status === "stopped" ? neutralTitle : null) ??
          title
      )}
    >
      <output>{status}</output>
      {body}
    </article>
  ),
}));
import type { MinimalAgent } from "@/lib/agents/types";

const agent: MinimalAgent = {
  id: 0,
  name: "Deep Research",
  description: "",
  tools: [],
  starter_messages: null,
  document_sets: [],
  is_public: true,
  is_listed: true,
  display_priority: null,
  is_featured: false,
  installation_policy: "AVAILABLE",
  builtin_persona: true,
  owner: null,
  owner_group: null,
  user_permission: "VIEWER",
};
const chatState: FullChatState = { agent };
const placement = { turn_index: 0, tab_index: 0 };

test("a later report start replaces the text of an earlier one", () => {
  const packets: ResearchAgentPacket[] = [
    {
      placement,
      obj: { type: PacketType.RESEARCH_AGENT_START, research_task: "Task" },
    },
    { placement, obj: { type: PacketType.INTERMEDIATE_REPORT_START } },
    {
      placement,
      obj: { type: PacketType.INTERMEDIATE_REPORT_DELTA, content: "Interim." },
    },
    { placement, obj: { type: PacketType.INTERMEDIATE_REPORT_START } },
    {
      placement,
      obj: {
        type: PacketType.INTERMEDIATE_REPORT_DELTA,
        content: "Child report",
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];

  render(
    <ResearchAgentRenderer
      packets={packets}
      nestedCalls={[]}
      state={chatState}
      onComplete={() => {}}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen={true}
    >
      {(results) => (
        <section aria-label="Research output">{results[0]?.content}</section>
      )}
    </ResearchAgentRenderer>
  );

  const output = screen.getByRole("region", { name: "Research output" });
  expect(output).toHaveTextContent("Child report");
  expect(output).not.toHaveTextContent("Interim.");
});

const start: ResearchAgentPacket = {
  placement,
  obj: { type: PacketType.RESEARCH_AGENT_START, research_task: "Task" },
};
const report: ResearchAgentPacket[] = [
  { placement, obj: { type: PacketType.INTERMEDIATE_REPORT_START } },
  {
    placement,
    obj: { type: PacketType.INTERMEDIATE_REPORT_DELTA, content: "Findings" },
  },
];
const end: ResearchAgentPacket = {
  placement,
  obj: { type: PacketType.SECTION_END },
};
const error: ResearchAgentPacket = {
  placement,
  obj: { type: PacketType.ERROR },
};

function searchCall(last: Packet["obj"] | null): NestedCall {
  const packets: Packet[] = [
    { placement, obj: { type: PacketType.SEARCH_TOOL_START } },
    {
      placement,
      obj: { type: PacketType.SEARCH_TOOL_QUERIES_DELTA, queries: ["q"] },
    },
  ];
  if (last) packets.push({ placement, obj: last });
  return { subTurnIndex: 0, packets, complete: last !== null };
}

function renderStep(
  packets: ResearchAgentPacket[],
  nestedCalls: NestedCall[] = [],
  stopReason?: StopReason
) {
  render(
    <ResearchAgentRenderer
      packets={packets}
      nestedCalls={nestedCalls}
      state={chatState}
      onComplete={() => {}}
      renderType={RenderType.FULL}
      animate={stopReason === undefined}
      stopPacketSeen={stopReason !== undefined}
      stopReason={stopReason}
    >
      {(results) => <>{results[0]?.content}</>}
    </ResearchAgentRenderer>
  );
}

function rowStatus(name: string | RegExp) {
  return screen.getByRole("article", { name }).querySelector("output");
}

test("a failed research agent says so on its task row", () => {
  renderStep([start, error]);
  expect(rowStatus("Research Task")).toHaveTextContent("error");
});

test("a research agent the user stopped shows a stopped task and report", () => {
  renderStep([start, ...report], [], StopReason.USER_CANCELLED);
  expect(rowStatus("Research Task")).toHaveTextContent("stopped");
  expect(rowStatus("Research Report")).toHaveTextContent("done");
});

test("a running research agent shows its report as running", () => {
  renderStep([start, ...report]);
  expect(rowStatus("Research Task")).toHaveTextContent("done");
  expect(rowStatus("Research Report")).toHaveTextContent("streaming");
});

test("a failed nested call says so without failing the research agent", () => {
  renderStep([start, ...report, end], [searchCall({ type: PacketType.ERROR })]);
  expect(rowStatus("Research Task")).toHaveTextContent("done");
  expect(rowStatus(/^Search/)).toHaveTextContent("error");
  expect(rowStatus("Research Report")).toHaveTextContent("done");
});

test("a nested call whose approval was rejected did not run, and did not fail", () => {
  const call = searchCall({ type: PacketType.ERROR });
  call.packets.splice(
    1,
    0,
    {
      placement,
      obj: {
        type: PacketType.TOOL_APPROVAL_REQUEST,
        approval_id: "approval",
        tool_call_id: "call",
        tool_name: "web_search",
        display_name: "Web search",
        arguments: {},
        agent_name: null,
      },
    },
    {
      placement,
      obj: {
        type: PacketType.TOOL_APPROVAL_RESOLVED,
        approval_id: "approval",
        outcome: "rejected",
      },
    }
  );
  renderStep([start, ...report, end], [call]);
  expect(rowStatus("Web search")).toHaveTextContent("stopped");
});

test.each<[string, StopReason | undefined, ResearchAgentPacket[], string]>([
  ["still runs with the agent", undefined, [start], "streaming"],
  ["ended with a finished agent", undefined, [start, end], "done"],
  ["was stopped with the agent", StopReason.USER_CANCELLED, [start], "stopped"],
])("a nested call left open %s", (_, stopReason, packets, status) => {
  renderStep(packets, [searchCall(null)], stopReason);
  expect(rowStatus(/^Search/)).toHaveTextContent(status);
});
