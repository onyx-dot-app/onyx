import { render, screen } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import {
  CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
  type CustomToolPacket,
  PacketType,
} from "@/app/app/services/streamingModels";
import { runStepKind } from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { HostPageToolRenderer } from "@/lib/timeline/chat/renderers/sandbox/HostPageToolRenderer";

const placement = { turn_index: 0, tab_index: 0 };
const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const STARTED: CustomToolPacket[] = [
  {
    placement,
    obj: {
      type: PacketType.CUSTOM_TOOL_START,
      tool_name: "host_page",
      display_name: "Publish artifact",
    },
  },
];

function ended(delta: {
  response_type: string;
  data?: Record<string, string | null>;
}): CustomToolPacket[] {
  return [
    ...STARTED,
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: "host_page",
        ...delta,
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
}

function hosted(title: string | null): CustomToolPacket[] {
  return ended({
    response_type: "json",
    data: { library_file_id: ARTIFACT_ID, name: "pipeline-review.html", title },
  });
}

function renderTitle(packets: CustomToolPacket[]) {
  render(
    <HostPageToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={jest.fn()}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen
    >
      {(results) => (
        <span>
          {toPlainString(results[0]?.doneStatus ?? results[0]?.status ?? "")}
        </span>
      )}
    </HostPageToolRenderer>
  );
}

test("a call that hosted a page names it by its title, as part of the publish", () => {
  renderTitle(hosted("Pipeline review"));
  expect(
    screen.getByText("Published Pipeline review as an artifact")
  ).toBeInTheDocument();
  expect(runStepKind(hosted("Pipeline review"))).toBe("publish");
});

test("a page without a title goes by its file name", () => {
  renderTitle(hosted(null));
  expect(
    screen.getByText("Published pipeline-review.html as an artifact")
  ).toBeInTheDocument();
});

test("a call that still runs says so", () => {
  renderTitle(STARTED);
  expect(screen.getByText("Publishing the artifact...")).toBeInTheDocument();
});

test("a refused call says that it hosted nothing", () => {
  renderTitle(ended({ response_type: CUSTOM_TOOL_ERROR_RESPONSE_TYPE }));
  expect(
    screen.getByText("Could not publish the artifact")
  ).toBeInTheDocument();
});
