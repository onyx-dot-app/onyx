import {
  buildEmptyMessage,
  messageTreeAfterRejectedSend,
  type MessageTreeState,
} from "@/app/app/services/messageTree";

test("rolling back a rejected regeneration keeps the live response preference", () => {
  const question = {
    ...buildEmptyMessage({ messageType: "user", parentNodeId: -3 }),
    nodeId: 1,
    childrenNodeIds: [2, 3],
    latestChildNodeId: 3,
    preferredResponseId: 2,
  };
  const answer = buildEmptyMessage({
    messageType: "assistant",
    parentNodeId: 1,
  });
  const before: MessageTreeState = new Map([
    [1, question],
    [2, { ...answer, nodeId: 2 }],
    [3, { ...answer, nodeId: 3 }],
  ]);
  const live = new Map(before);
  live.set(1, {
    ...question,
    childrenNodeIds: [2, 3, 4],
    latestChildNodeId: 4,
    preferredResponseId: 3,
  });
  live.set(4, { ...answer, nodeId: 4 });

  const restored = messageTreeAfterRejectedSend(before, live, 1);

  expect(restored.get(1)).toEqual({ ...question, preferredResponseId: 3 });
  expect([...restored.keys()]).toEqual([1, 2, 3]);
  expect(live.get(1)?.latestChildNodeId).toBe(4);
});
