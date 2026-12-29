import { render, screen } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import {
  CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
  type CustomToolPacket,
  PacketType,
} from "@/app/app/services/streamingModels";
import { useIsHostedPage } from "@/lib/hostedPages/hooks";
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
      display_name: "Host page",
    },
  },
  {
    placement,
    obj: {
      type: PacketType.CUSTOM_TOOL_ARGS,
      tool_name: "host_page",
      tool_args: { library_file_id: ARTIFACT_ID },
    },
  },
];
const HOSTED: CustomToolPacket[] = [
  ...STARTED,
  {
    placement,
    obj: {
      type: PacketType.CUSTOM_TOOL_DELTA,
      tool_name: "host_page",
      response_type: "json",
      data: { library_file_id: ARTIFACT_ID, name: "Pipeline review" },
    },
  },
  { placement, obj: { type: PacketType.SECTION_END } },
];
const REFUSED: CustomToolPacket[] = [
  ...STARTED,
  {
    placement,
    obj: {
      type: PacketType.CUSTOM_TOOL_DELTA,
      tool_name: "host_page",
      response_type: CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
    },
  },
  { placement, obj: { type: PacketType.SECTION_END } },
];

function FileTabState() {
  return <span>{`hosted: ${useIsHostedPage(ARTIFACT_ID)}`}</span>;
}

/** The call's row title, beside a file tab's read of the hosted state. */
function call(packets: CustomToolPacket[]) {
  return (
    <>
      <FileTabState />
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
    </>
  );
}

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200 });
}

describe("the agent's call that hosts a page", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
  });

  afterEach(() => jest.restoreAllMocks());

  test("names the page, and counts as part of the publish", async () => {
    fetchMock.mockImplementation(async () => json({ hosted: true }));
    render(call(HOSTED));
    expect(
      screen.getByText("Hosted Pipeline review as a page")
    ).toBeInTheDocument();
    expect(runStepKind(HOSTED)).toBe("publish");
    await screen.findByText("hosted: true");
  });

  test("reads the file tab's state again when it ends", async () => {
    fetchMock.mockResolvedValueOnce(json({ hosted: false }));
    const view = render(call(STARTED));
    expect(screen.getByText("Hosting the page...")).toBeInTheDocument();
    await screen.findByText("hosted: false");

    fetchMock.mockResolvedValueOnce(json({ hosted: true }));
    view.rerender(call(HOSTED));
    await screen.findByText("hosted: true");
  });

  test("says that a refused call hosted nothing", async () => {
    fetchMock.mockImplementation(async () => json({ hosted: false }));
    render(call(REFUSED));
    expect(screen.getByText("Could not host the page")).toBeInTheDocument();
    await screen.findByText("hosted: false");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
