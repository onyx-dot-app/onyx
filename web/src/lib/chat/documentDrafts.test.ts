import {
  LIBRARY_WRITE_TOOL_TYPE,
  PacketType,
  type PublishFilesToolPacket,
} from "@/app/app/services/streamingModels";
import { readPublishCall } from "@/lib/chat/documentDrafts";

function delta(content: string): PublishFilesToolPacket {
  return {
    placement: { turn_index: 0, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_CALL_ARGUMENT_DELTA,
      tool_type: LIBRARY_WRITE_TOOL_TYPE,
      tool_id: "",
      argument_deltas: { content },
    },
  };
}

test("a read that continues from an earlier read gives the whole document", () => {
  const packets = ["# Du", "ck", "\n\nA duck."].map(delta);
  readPublishCall(packets.slice(0, 1));
  readPublishCall(packets.slice(0, 2));
  expect(readPublishCall(packets).written?.content).toBe("# Duck\n\nA duck.");
  expect(readPublishCall(packets)).toBe(readPublishCall([...packets]));
});
