import { render, screen } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { DeepResearchPlanRenderer } from "@/lib/timeline/chat/renderers/deepresearch/DeepResearchPlanRenderer";
import {
  FullChatState,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import {
  DeepResearchPlanPacket,
  PacketType,
} from "@/app/app/services/streamingModels";
import type { MinimalAgent } from "@/lib/agents/types";
import type { ExpandableTextDisplayProps } from "@/refresh-components/texts/ExpandableTextDisplay";

jest.mock("@/refresh-components/texts/ExpandableTextDisplay", () => ({
  __esModule: true,
  default: ({ content, isStreaming }: ExpandableTextDisplayProps) => (
    <section aria-label={isStreaming ? "streaming plan" : "plan"}>
      {content}
    </section>
  ),
}));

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
const start: DeepResearchPlanPacket = {
  placement,
  obj: { type: PacketType.DEEP_RESEARCH_PLAN_START },
};
const delta: DeepResearchPlanPacket = {
  placement,
  obj: { type: PacketType.DEEP_RESEARCH_PLAN_DELTA, content: "1. Look" },
};

function renderPlan(packets: DeepResearchPlanPacket[], stopPacketSeen = false) {
  render(
    <DeepResearchPlanRenderer
      packets={packets}
      nestedCalls={[]}
      state={chatState}
      onComplete={() => {}}
      renderType={RenderType.FULL}
      animate={!stopPacketSeen}
      stopPacketSeen={stopPacketSeen}
    >
      {(results) => (
        <>
          <h1>{toPlainString(results[0]?.status ?? "")}</h1>
          <h2>{toPlainString(results[0]?.doneStatus ?? "")}</h2>
          {results[0]?.content}
        </>
      )}
    </DeepResearchPlanRenderer>
  );
}

test("a plan has a running title, a done title and no body before its first words", () => {
  renderPlan([start]);
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
    "Generating plan..."
  );
  expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
    "Generated plan"
  );
  expect(screen.queryByRole("region")).toBeNull();
});

test("a plan that still arrives shows as streaming", () => {
  renderPlan([start, delta]);
  expect(
    screen.getByRole("region", { name: "streaming plan" })
  ).toHaveTextContent("1. Look");
});

test.each<[string, DeepResearchPlanPacket[], boolean]>([
  [
    "finished",
    [start, delta, { placement, obj: { type: PacketType.SECTION_END } }],
    false,
  ],
  [
    "failed",
    [start, delta, { placement, obj: { type: PacketType.ERROR } }],
    false,
  ],
  ["was stopped", [start, delta], true],
])("a plan that %s shows its whole text", (_, packets, stopPacketSeen) => {
  renderPlan(packets, stopPacketSeen);
  expect(screen.getByRole("region", { name: "plan" })).toHaveTextContent(
    "1. Look"
  );
});
