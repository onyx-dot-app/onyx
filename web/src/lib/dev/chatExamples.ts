import {
  ChatSessionSharedStatus,
  toChatSession,
  type BackendChatSession,
  type BackendMessage,
} from "@/app/app/types";
import { StopReason, type Packet } from "@/app/app/services/streamingModels";
import type { Project } from "@/lib/projects/types";
interface Turn {
  question: string;
  answer: string;
}
interface Example extends Turn {
  name: string;
  followups?: Turn[];
}
export const metrics =
  "week,signups,activations\n1,100,72\n2,100,78\n3,100,84\n";
const projectChats: Example[] = [
  {
    name: "Project brief",
    question: "What are we shipping?",
    answer:
      "A shared inbox for product feedback. It brings notes from interviews and support into a single review queue.",
    followups: [
      {
        question: "Who owns the launch?",
        answer:
          "Riley owns engineering, Jordan owns docs, and Sam is the support contact. The go/no-go review is Thursday.",
      },
    ],
  },
  {
    name: "Release notes",
    question: "Draft the release summary.",
    answer:
      "## This week\n\n- Filter conversations by project.\n- Find recent files directly from the composer.\n- Use the keyboard to switch between answers.",
  },
  {
    name: "Interview synthesis",
    question: "What came up in the last five interviews?",
    answer:
      "Four people wanted **better filtering**. Three asked for keyboard navigation.\n\n> I want to compare answers without losing my place.",
  },
  {
    name: "Experiment design",
    question: "Design a test for the new welcome screen.",
    answer:
      "Randomly assign new workspaces to the current or revised welcome screen. Measure first search within 10 minutes and retention after one week.",
  },
  {
    name: "Accessibility checks",
    question: "How should we test the command menu?",
    answer:
      "1. Open it with the keyboard.\n2. Navigate every item using arrow keys.\n3. Press Escape.\n4. Confirm focus returns to the trigger.",
  },
  {
    name: "Architecture review",
    question: "Diagram the request path.",
    answer:
      "```mermaid\nflowchart LR\n  Browser --> API\n  API --> Queue\n  Queue --> Worker\n  Worker --> Database\n```\n\nThe worker writes results asynchronously. The client can reconnect using its last cursor.",
  },
];

function buildChat(
  example: Example,
  index: number,
  now: number
): BackendChatSession {
  const id = `dev-chat-${index + 1}`;
  const time = new Date(now - index * 3600000).toISOString();
  const messages: BackendMessage[] = [];
  const packets: Packet[][] = [];
  function append(type: string, parent: BackendMessage | null, text: string) {
    const message: BackendMessage = {
      message_id: -(900000 + index * 100 + messages.length),
      message_type: type,
      parent_message: parent?.message_id ?? null,
      latest_child_message: null,
      message: text,
      time_sent: time,
      chat_session_id: id,
      files: [],
      context_docs: [],
      citations: {},
      tool_call: null,
      alternate_assistant_id: null,
      overridden_model: "",
      model_display_name: null,
      research_type: null,
      rephrased_query: null,
      current_feedback: null,
      sub_questions: [],
      comments: null,
      parentMessageId: null,
      refined_answer_improvement: null,
      is_agentic: null,
      preferred_response_id: null,
      is_multi_model_response: false,
      error: null,
    };
    if (parent) parent.latest_child_message = message.message_id;
    messages.push(message);
    return message;
  }
  let parent = append("system", null, "");
  for (const turn of [example, ...(example.followups ?? [])]) {
    const question = append("user", parent, turn.question);
    const answer = append("assistant", question, turn.answer);
    packets.push([
      {
        placement: { turn_index: 0 },
        obj: {
          type: "message_start",
          id: String(answer.message_id),
          content: "",
          final_documents: [],
        },
      },
      {
        placement: { turn_index: 0 },
        obj: { type: "message_delta", content: turn.answer },
      },
      { placement: { turn_index: 0 }, obj: { type: "message_end" } },
      {
        placement: { turn_index: 1 },
        obj: { type: "stop", stop_reason: StopReason.FINISHED },
      },
    ]);
    parent = answer;
  }
  return {
    chat_session_id: id,
    description: example.name,
    persona_id: 0,
    persona_name: "Assistant",
    messages,
    packets,
    is_processing: false,
    current_stream: null,
    time_created: time,
    time_updated: time,
    shared_status: ChatSessionSharedStatus.Private,
    current_temperature_override: null,
    current_reasoning_effort_override: null,
    owner_name: null,
  };
}

export function chatExamples(now: number, userId: string) {
  const chats = projectChats.map((example, index) =>
    buildChat(example, index, now)
  );
  const sessions = chats.map(toChatSession);
  const projects: Project[] = [
    [
      "Launch room",
      "Lead with release blockers, owners, and dates. Include a checklist for engineering and support.",
    ],
    [
      "Product research",
      "Quote the interview evidence for each finding. Separate observations from recommendations.",
    ],
    [
      "Engineering handbook",
      "Prefer reproducible steps and include a diagram when it clarifies the design.",
    ],
  ].map(([name, instructions], i) => {
    const id = 9860000001 + i;
    return {
      id,
      name: name ?? "",
      instructions: instructions ?? "",
      description: null,
      user_id: userId,
      created_at: new Date(now).toISOString(),
      chat_sessions: sessions
        .slice(i * 2, (i + 1) * 2)
        .map((session) => ({ ...session, project_id: id })),
    };
  });
  return { chats, projects };
}
