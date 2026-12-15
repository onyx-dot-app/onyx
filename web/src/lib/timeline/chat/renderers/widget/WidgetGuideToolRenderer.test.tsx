import { render, screen } from "@tests/setup/test-utils";
import { RunStep } from "@/lib/timeline/components/RunStep";
import type { TimelineEntryStatus } from "@/lib/timeline/types";
import {
  type Packet,
  PacketType,
  type WidgetGuideToolPacket,
} from "@/app/app/services/streamingModels";
import {
  type MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { WidgetGuideToolRenderer } from "@/lib/timeline/chat/renderers/widget/WidgetGuideToolRenderer";
import {
  findRenderer,
  runStepKind,
} from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";

const placement = { turn_index: 0, tab_index: 0 };

function renderRow<P extends Packet>(
  Renderer: MessageRenderer<P, {}>,
  packets: P[],
  status: TimelineEntryStatus
) {
  render(
    <Renderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={() => {}}
      renderType={RenderType.FULL}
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
    </Renderer>
  );
}

describe("WidgetGuideToolRenderer", () => {
  const guide = (modules: string[]): WidgetGuideToolPacket[] => [
    { placement, obj: { type: PacketType.WIDGET_GUIDE_START, modules } },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];

  test("names the modules that the model read", () => {
    renderRow(WidgetGuideToolRenderer, guide(["chart", "diagram"]), "done");
    expect(
      screen.getByText("Read the visuals guide: chart, diagram")
    ).toBeInTheDocument();
  });

  test("reads as one line without modules", () => {
    renderRow(WidgetGuideToolRenderer, guide([]), "done");
    expect(screen.getByText("Read the visuals guide")).toBeInTheDocument();
  });
});

describe("findRenderer", () => {
  test("dispatches on the packet type, not on a tool name", () => {
    const guide: Packet[] = [
      { placement, obj: { type: PacketType.WIDGET_GUIDE_START, modules: [] } },
    ];
    expect(findRenderer({ packets: guide })).toBe(WidgetGuideToolRenderer);
  });

  test("a run summary leaves out the guide", () => {
    expect(
      runStepKind([
        {
          placement,
          obj: { type: PacketType.WIDGET_GUIDE_START, modules: [] },
        },
      ])
    ).toBeNull();
  });
});
