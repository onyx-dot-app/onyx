import type { Packet } from "@/app/app/services/streamingModels";
import { chatExamples } from "@/lib/dev/chatExamples";
import { processRawChatHistory } from "@/app/app/services/lib";
import { getLatestMessageChain } from "@/app/app/services/messageTree";
import { replayPackets, replaySource } from "./DevChatTools";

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

it("streams only the last answer without changing saved messages or earlier turns", () => {
  const chat = chatExamples(0, "member").chats.find(
    (c) => c.description === "Long conversation"
  )!;
  const messageTree = processRawChatHistory(chat.messages, chat.packets);
  const messages = getLatestMessageChain(messageTree);
  const answer = messages.at(-1)!;
  const packets = replayPackets(answer.packets, answer.restoredPacketCount);
  const frame = replaySource(
    {
      messages,
      messageTree,
      chatState: "input",
      loadError: null,
      error: null,
      hasOlderMessages: false,
    },
    { answer, packets, count: 2, speed: 1, run: 1, paused: true }
  );
  expect(frame.chatState).toBe("streaming");
  expect(frame.messages.slice(0, -1)).toEqual(messages.slice(0, -1));
  expect(frame.messages.at(-1)?.packets).toEqual(packets.slice(0, 2));
  expect(frame.messageTree?.get(answer.nodeId)).toBe(frame.messages.at(-1));
  expect(messageTree.get(answer.nodeId)).toBe(answer);
  expect(answer.packets.length).toBeGreaterThan(2);
});
