import { render, screen } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import {
  type FetchToolPacket,
  PacketType,
} from "@/app/app/services/streamingModels";
import type { OnyxDocument } from "@/lib/search/types";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { FetchToolRenderer } from "@/lib/timeline/chat/renderers/fetch/FetchToolRenderer";

const placement = { turn_index: 0, tab_index: 0 };
const URLS = ["https://a.test/one", "https://a.test/two"];

function packets(opened: string[]): FetchToolPacket[] {
  return [
    { placement, obj: { type: PacketType.FETCH_TOOL_START } },
    { placement, obj: { type: PacketType.FETCH_TOOL_URLS, urls: URLS } },
    ...opened.map(
      (url): FetchToolPacket => ({
        placement,
        obj: {
          type: PacketType.FETCH_TOOL_DOCUMENTS,
          documents: [{ document_id: url, link: url } as OnyxDocument],
          urls: [url],
        },
      })
    ),
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
}

function renderTitle(toolPackets: FetchToolPacket[]) {
  render(
    <FetchToolRenderer
      packets={toolPackets}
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
    </FetchToolRenderer>
  );
}

test("a fetch that opened no page says so, with the count of its URLs", () => {
  renderTitle(packets([]));
  expect(screen.getByText("Could not open 2 web pages")).toBeInTheDocument();
});

test("a fetch that opened some pages counts the pages it read", () => {
  renderTitle(packets([URLS[0]!]));
  expect(screen.getByText("Browsed 1 web page")).toBeInTheDocument();
});
