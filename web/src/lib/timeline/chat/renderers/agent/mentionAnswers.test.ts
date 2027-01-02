import { chatNeedsAgentLabels } from "@/lib/timeline/chat/renderers/agent/mentionAnswers";

const CHAT_AGENT = 7;

type Messages = Parameters<typeof chatNeedsAgentLabels>[0];

test.each<[string, Messages, boolean]>([
  [
    "a chat that only its own agent answers needs none",
    [
      { type: "user" },
      { type: "assistant", agent: { id: CHAT_AGENT } },
      { type: "user" },
      // A live answer has no saved agent yet.
      { type: "assistant" },
    ],
    false,
  ],
  [
    "a question that names another agent needs them",
    [
      {
        type: "user",
        mentions: [{ type: "agent", persona_id: 9, name: "Budget" }],
      },
      { type: "assistant", agent: { id: CHAT_AGENT } },
    ],
    true,
  ],
  [
    "a question that names the chat's own agent needs none",
    [
      {
        type: "user",
        mentions: [{ type: "agent", persona_id: CHAT_AGENT, name: "Travel" }],
      },
      { type: "assistant", agent: { id: CHAT_AGENT } },
    ],
    false,
  ],
  [
    "answers from two agents need them",
    [
      { type: "user" },
      { type: "assistant", agent: { id: 9 } },
      { type: "user" },
      { type: "assistant", agent: { id: CHAT_AGENT } },
    ],
    true,
  ],
  [
    "an answer by another agent than the chat's needs them",
    [{ type: "user" }, { type: "assistant", agent: { id: 9 } }],
    true,
  ],
])("agent labels: %s", (_, messages, needed) => {
  expect(chatNeedsAgentLabels(messages, CHAT_AGENT)).toBe(needed);
});
