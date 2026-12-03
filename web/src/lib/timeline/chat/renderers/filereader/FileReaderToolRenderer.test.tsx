import { render, screen } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import {
  FileReaderToolPacket,
  PacketType,
} from "@/app/app/services/streamingModels";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { FileReaderToolRenderer } from "@/lib/timeline/chat/renderers/filereader/FileReaderToolRenderer";

const placement = { turn_index: 0, tab_index: 0 };

type End = "running" | "read" | "ended" | "error";

function call(end: End): FileReaderToolPacket[] {
  const packets: FileReaderToolPacket[] = [
    { placement, obj: { type: PacketType.FILE_READER_START } },
  ];
  if (end === "read")
    packets.push({
      placement,
      obj: {
        type: PacketType.FILE_READER_RESULT,
        file_name: "notes.txt",
        file_id: "file-1",
        start_char: 0,
        end_char: 500,
        total_chars: 12000,
        preview_start: "first lines",
        preview_end: "",
      },
    });
  if (end === "error")
    packets.push({ placement, obj: { type: PacketType.ERROR } });
  if (end !== "running")
    packets.push({ placement, obj: { type: PacketType.SECTION_END } });
  return packets;
}

// The title of a finished step, as RunStep picks it.
function renderTitle(packets: FileReaderToolPacket[]) {
  render(
    <FileReaderToolRenderer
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
    </FileReaderToolRenderer>
  );
}

test.each<{ end: End; title: string }>([
  { end: "running", title: "Reading file..." },
  { end: "read", title: "Read notes.txt (chars 0–500 of 12,000)" },
  // Rejected or stopped: the packets do not tell which.
  { end: "ended", title: "File not read" },
  { end: "error", title: "Could not read file" },
])("a $end file read is titled $title", ({ end, title }) => {
  renderTitle(call(end));
  expect(screen.getByText(title)).toBeInTheDocument();
});
