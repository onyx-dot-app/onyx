import { render, screen, setupUser } from "@tests/setup/test-utils";
import { SeedContext } from "@/lib/dev/hooks";
import type { DemoRecord } from "@onyx-ai/shared/api";
import type { Packet } from "@/app/app/services/streamingModels";
import { chatExamples } from "@/lib/dev/chatExamples";
import { processRawChatHistory } from "@/app/app/services/lib";
import { getLatestMessageChain } from "@/app/app/services/messageTree";
import {
  replayPackets,
  replaySource,
  replayPlan,
  ReplayActions,
} from "./DevChatTools";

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
    (c) => c.description === "Project brief"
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

const approval: Packet = {
  placement,
  obj: {
    type: "tool_approval_request",
    approval_id: "dev-review",
    tool_call_id: "dev-draft",
    tool_name: "send_message",
    display_name: "Send message",
    arguments: {},
    agent_name: null,
  },
};
const pending = {
  scope: "chats",
  id: "approval",
  category: "Tool approval",
  title: "Post",
  detail: "Draft",
  state: "Awaiting approval",
  actions: [],
} as const;

it("stops even fast playback at a pending demo approval and resolves without modifying the recording", () => {
  const packets = [approval, end];
  const row: DemoRecord = { ...pending, actions: ["approve", "reject"] };
  const plan = replayPlan(packets, [row]);
  expect(plan.limit).toBe(1);

  for (const [state, outcome] of [
    ["Succeeded", "approved"],
    ["Rejected", "rejected"],
    ["Cancelled", "cancelled"],
  ] as const) {
    const resolved = replayPlan(packets, [{ ...row, state }]);
    expect(resolved.limit).toBe(resolved.packets.length);
    expect(resolved.packets.map((p) => p.obj.type)).toEqual([
      "tool_approval_request",
      "tool_approval_resolved",
      "section_end",
      "stop",
    ]);
    expect(resolved.packets[1]?.obj).toMatchObject({
      approval_id: "dev-review",
      outcome,
    });
    expect(replayPlan(resolved.packets, [row]).packets).toBe(resolved.packets);
  }
  expect(replayPlan(packets, []).packets).toBe(packets);
  expect(packets).toEqual([approval, end]);
});

it("waits on a recorded background agent, carries queued follow-ups, and suppresses results after cancellation", () => {
  const agent: DemoRecord = {
    ...pending,
    id: "agent",
    state: "Running",
    actions: ["resume", "cancel"],
  };
  const inbox: DemoRecord = { ...agent, id: "inbox", state: "Queued" };
  const start: Packet = {
    placement,
    obj: { type: "research_agent_start", research_task: "Review" },
  };
  const answer = delta("Answer");
  const packets = [start, answer, end];
  const active = replayPlan(packets, [agent, inbox]);
  expect(active.rows).toEqual([agent, inbox]);
  expect(active.limit).toBe(1);
  const completed = replayPlan(packets, [
    { ...agent, state: "Succeeded" },
    inbox,
  ]);
  expect(completed.limit).toBe(3);
  expect(completed.packets).toBe(packets);
  const cancelled = replayPlan(packets, [
    { ...agent, state: "Cancelled" },
    inbox,
  ]);
  expect(cancelled.packets).not.toContain(answer);
  expect(cancelled.limit).toBe(cancelled.packets.length);
  expect(replayPlan([answer, end], [agent, inbox]).rows).toEqual([]);
});

it("routes replay decisions only to the workspace simulation", async () => {
  const transition = jest.fn().mockResolvedValue(undefined);
  const user = setupUser();
  const row: DemoRecord = { ...pending, actions: ["approve", "reject"] };
  render(
    <SeedContext.Provider value={{ transition }}>
      <ReplayActions rows={[row]} />
    </SeedContext.Provider>
  );
  await user.click(screen.getByRole("button", { name: "Approve" }));
  expect(transition).toHaveBeenCalledWith({
    id: "approval",
    action: "approve",
  });
  expect(transition).toHaveBeenCalledTimes(1);
});
