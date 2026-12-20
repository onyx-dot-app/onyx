import type { BackendMessage, Message } from "@/app/app/types";
import { PacketType, type Packet } from "@/app/app/services/streamingModels";
import {
  COMPACTION_CHECK_DELAY_MS,
  markCompactedResponses,
  needsCompactionCheck,
  responseContextCompacted,
} from "@/lib/chat/contextCompaction";

const compactionPacket: Packet = {
  placement: { turn_index: 1 },
  obj: { type: PacketType.CONTEXT_COMPACTION },
};

function message(overrides: Partial<Message> = {}): Message {
  return {
    nodeId: 2,
    messageId: 2,
    parentNodeId: 1,
    type: "assistant",
    message: "",
    files: [],
    toolCall: null,
    packets: [],
    ...overrides,
  };
}

const user = message({ nodeId: 1, messageId: 1, type: "user" });
const ENDED_AT = Date.parse("2026-12-19T10:00:00Z");

describe("responseContextCompacted", () => {
  test("reads the saved field", () => {
    expect(responseContextCompacted(message({ contextCompacted: true }))).toBe(
      true
    );
    expect(responseContextCompacted(message())).toBe(false);
  });

  test("reads the packet of a live response", () => {
    expect(
      responseContextCompacted(message({ packets: [compactionPacket] }))
    ).toBe(true);
  });
});

describe("needsCompactionCheck", () => {
  const response = message({
    timeSent: new Date(ENDED_AT - 10_000).toISOString(),
    processingDurationSeconds: 10,
  });

  test("waits until the response ended at least the delay ago", () => {
    expect(
      needsCompactionCheck(
        [user, response],
        ENDED_AT + COMPACTION_CHECK_DELAY_MS - 1,
        null
      )
    ).toBe(false);
    expect(
      needsCompactionCheck(
        [user, response],
        ENDED_AT + COMPACTION_CHECK_DELAY_MS,
        null
      )
    ).toBe(true);
  });

  test("waits the delay between two checks", () => {
    const now = ENDED_AT + 10 * COMPACTION_CHECK_DELAY_MS;
    expect(needsCompactionCheck([user, response], now, now - 1_000)).toBe(
      false
    );
    expect(
      needsCompactionCheck(
        [user, response],
        now,
        now - COMPACTION_CHECK_DELAY_MS
      )
    ).toBe(true);
  });

  test("skips a compacted, unsaved or missing response", () => {
    const now = ENDED_AT + 10 * COMPACTION_CHECK_DELAY_MS;
    expect(
      needsCompactionCheck(
        [user, { ...response, contextCompacted: true }],
        now,
        null
      )
    ).toBe(false);
    expect(
      needsCompactionCheck(
        [user, { ...response, messageId: undefined }],
        now,
        null
      )
    ).toBe(false);
    expect(needsCompactionCheck([user], now, null)).toBe(false);
  });
});

describe("markCompactedResponses", () => {
  const saved = (id: number, compacted: boolean) =>
    ({ message_id: id, context_compacted: compacted }) as BackendMessage;

  test("marks the loaded responses that the page says compacted", () => {
    const response = message();
    const tree = new Map([
      [1, user],
      [2, response],
    ]);
    const next = markCompactedResponses(tree, [
      saved(1, false),
      saved(2, true),
    ]);
    expect(next).not.toBe(tree);
    expect(next.get(2)).toEqual({ ...response, contextCompacted: true });
    expect(next.get(1)).toBe(user);
  });

  test("keeps the tree when nothing changes", () => {
    const tree = new Map([
      [1, user],
      [2, message({ contextCompacted: true })],
    ]);
    expect(markCompactedResponses(tree, [saved(2, true)])).toBe(tree);
    expect(markCompactedResponses(tree, [saved(9, true)])).toBe(tree);
  });

  test("matches a live node by its saved message id", () => {
    const live = message({ nodeId: -5, messageId: 7 });
    const tree = new Map([[-5, live]]);
    expect(
      markCompactedResponses(tree, [saved(7, true)]).get(-5)?.contextCompacted
    ).toBe(true);
  });
});
