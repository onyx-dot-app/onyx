import { render, screen } from "@tests/setup/test-utils";
import { RunStep } from "@/lib/timeline/components/RunStep";
import type { TimelineEntryStatus } from "@/lib/timeline/types";
import {
  type Packet,
  PacketType,
  type ShowWidgetToolPacket,
  type WidgetGuideToolPacket,
} from "@/app/app/services/streamingModels";
import {
  type MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import {
  ShowWidgetToolRenderer,
  WidgetGuideToolRenderer,
} from "@/lib/timeline/chat/renderers/widget/WidgetToolRenderers";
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

const delta = (title: string): ShowWidgetToolPacket => ({
  placement,
  obj: {
    type: PacketType.TOOL_CALL_ARGUMENT_DELTA,
    tool_type: "show_widget",
    tool_id: "call-1",
    argument_deltas: { title },
  },
});
const start = (complete: boolean): ShowWidgetToolPacket => ({
  placement,
  obj: {
    type: PacketType.SHOW_WIDGET_START,
    title: "sales_chart",
    widget_code: "<svg></svg>",
    complete,
  },
});
const end: ShowWidgetToolPacket = {
  placement,
  obj: { type: PacketType.SECTION_END },
};

describe("ShowWidgetToolRenderer", () => {
  test("names the visual from its streamed title while it draws", () => {
    renderRow(
      ShowWidgetToolRenderer,
      [delta("sales_"), delta("chart")],
      "streaming"
    );
    expect(screen.getByText("sales_chart").parentElement).toHaveTextContent(
      "Drawing sales_chart"
    );
  });

  test("says a visual is drawing before its title arrives", () => {
    renderRow(ShowWidgetToolRenderer, [delta("")], "streaming");
    expect(screen.getByText("Drawing a visual")).toBeInTheDocument();
  });

  test.each<{
    scenario: string;
    packets: ShowWidgetToolPacket[];
    status: TimelineEntryStatus;
    title: string;
  }>([
    {
      scenario: "complete",
      packets: [start(true), end],
      status: "done",
      title: "Drew sales_chart",
    },
    {
      scenario: "interrupted",
      packets: [start(false), end],
      status: "done",
      title: "Stopped drawing",
    },
    {
      scenario: "refused",
      packets: [
        delta("x"),
        { placement, obj: { type: PacketType.ERROR } },
        end,
      ],
      status: "error",
      title: "Could not draw the visual",
    },
  ])("a $scenario call is titled $title", ({ packets, status, title }) => {
    renderRow(ShowWidgetToolRenderer, packets, status);
    expect(document.body).toHaveTextContent(title);
  });
});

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
  test("dispatches on the packet types, not on a tool name", () => {
    const guide: Packet[] = [
      { placement, obj: { type: PacketType.WIDGET_GUIDE_START, modules: [] } },
    ];
    expect(findRenderer({ packets: guide })).toBe(WidgetGuideToolRenderer);
    expect(findRenderer({ packets: [delta("x")] })).toBe(
      ShowWidgetToolRenderer
    );
    expect(findRenderer({ packets: [start(true)] })).toBe(
      ShowWidgetToolRenderer
    );
  });

  test("a run summary counts visuals and leaves out the guide", () => {
    expect(runStepKind([start(true), end])).toBe("visual");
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
