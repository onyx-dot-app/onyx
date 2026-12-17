import type { Packet } from "@/app/app/services/streamingModels";
import { replayPackets } from "./DevChatTools";

const placement = { turn_index: 2 };
const end: Packet = { placement, obj: { type: "stop" } };
const delta = (content: string): Packet => ({
  placement,
  obj: { type: "message_delta", content },
});

it("streams a saved answer in pieces without changing its markdown or placement", () => {
  const answer = "12345678901🌎\n\n**Next step**\n\n`code`";
  const packets = [delta(answer), end];
  const replay = replayPackets(packets, packets.length);
  expect(replay.length).toBeGreaterThan(2);
  expect(replay[0]).toEqual(delta("12345678901🌎"));
  expect(replay.at(-1)).toBe(end);
  expect(
    replay
      .map(({ obj }) => (obj.type === "message_delta" ? obj.content : ""))
      .join("")
  ).toBe(answer);
  expect(packets).toEqual([delta(answer), end]);
});

it("takes a snapshot and preserves the original live packet boundaries", () => {
  const packets = [delta("a longer text delta"), delta("second"), end];
  const replay = replayPackets(packets);
  expect(replay).toEqual(packets);
  packets.pop();
  expect(replay.at(-1)).toBe(end);
});

it("keeps a live single delta intact even after a restored prefix", () => {
  const packets = [delta("a single long live delta"), end];
  expect(replayPackets(packets)).toEqual(packets);
  expect(replayPackets(packets, 1)).toEqual(packets);
});
