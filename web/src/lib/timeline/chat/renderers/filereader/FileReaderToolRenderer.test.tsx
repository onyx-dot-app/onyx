import { render, screen } from "@tests/setup/test-utils";
import { RunStep } from "@/lib/timeline/components/RunStep";
import type { TimelineEntryStatus } from "@/lib/timeline/types";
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

// The step's row, as the timeline composes it for a step with that status.
function renderRow(
  packets: FileReaderToolPacket[],
  status: TimelineEntryStatus
) {
  render(
    <FileReaderToolRenderer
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
    </FileReaderToolRenderer>
  );
}

test.each<{ end: End; title: string }>([
  { end: "running", title: "Reading file..." },
  // Rejected or stopped: the packets do not tell which.
  { end: "ended", title: "File not read" },
  { end: "error", title: "Could not read file" },
])("a $end file read is titled $title", ({ end, title }) => {
  const status =
    end === "running" ? "streaming" : end === "error" ? "error" : "done";
  renderRow(call(end), status);
  expect(screen.getByText(title)).toBeInTheDocument();
});

test("a finished file read names the file and the range it read", () => {
  renderRow(call("read"), "done");
  expect(screen.getByText("notes.txt").parentElement).toHaveTextContent(
    "Read notes.txt (chars 0–500 of 12,000)"
  );
});

test("a file read the stream left open is not titled as still reading", () => {
  renderRow(call("running"), "done");
  expect(screen.getByText("File not read")).toBeInTheDocument();
});

test("a file read the user stopped keeps its running title", () => {
  renderRow(call("running"), "stopped");
  expect(screen.getByText("Reading file...")).toBeInTheDocument();
});
