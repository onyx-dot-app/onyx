import {
  ChatFileType,
  ChatSessionSharedStatus,
  type FileDescriptor,
  toChatSession,
  type BackendChatSession,
  type BackendMessage,
} from "@/app/app/types";
import { StopReason, type Packet } from "@/app/app/services/streamingModels";
import {
  UserFileStatus,
  type Project,
  type ProjectFile,
} from "@/lib/projects/types";

interface Turn {
  attachment?: FileDescriptor;
  question: string;
  answer: string;
}
interface Example extends Turn {
  name: string;
  followups?: Turn[];
}
const metrics = "week,signups,activations\n1,100,72\n2,100,78\n3,100,84\n";
const metricsFile = {
  id: "dev-file-0",
  type: ChatFileType.TABULAR,
  name: "metrics.csv",
};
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
    followups: [
      {
        attachment: metricsFile,
        question: "How did activation change over these three weeks?",
        answer:
          "With 100 signups each week, activation rose from **72%** to **84%**. That is a gain of 12 percentage points.",
      },
    ],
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
  {
    name: "Archive coverage",
    question: "What does each inspection record contain?",
    answer:
      "Each file records the inspection number, the site and a follow-up decision. A review is required every tenth inspection.",
  },
  {
    name: "Next inspection",
    question: "Which recent inspection needs a follow-up?",
    answer:
      "Inspection 100 needs review. Ask the site lead to confirm the remediation date before closing it.",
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
    if (turn.attachment) question.files = [turn.attachment];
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
    current_long_context: false,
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
      "Launch brief",
      "Lead with release blockers, owners, and dates. Include a checklist for engineering and support.",
    ],
    [
      "Research notes",
      "Quote the interview evidence for each finding. Separate observations from recommendations.",
    ],
    [
      "Engineering field guide",
      "Prefer reproducible steps and include a diagram when it clarifies the design.",
    ],
    [
      "Inspection archive",
      "Identify records by inspection number and flag outstanding reviews.",
    ],
    [
      "New workspace",
      "Record the goal and identify a decision maker before starting.",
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

// Construct the archive only for file and project detail requests.
export function projectFiles(project: Project, chats: BackendChatSession[]) {
  function file(
    id: string,
    name: string,
    text: string,
    status = UserFileStatus.COMPLETED,
    mime = "text/plain",
    type = ChatFileType.PLAIN_TEXT
  ) {
    const complete = status === UserFileStatus.COMPLETED;
    const metadata: ProjectFile = {
      id,
      file_id: id,
      project_id: project.id,
      user_id: project.user_id,
      name,
      status,
      created_at: project.created_at,
      last_accessed_at: project.created_at,
      file_type: mime,
      chat_file_type: type,
      token_count: complete ? Math.ceil(text.length / 4) : null,
      chunk_count: complete ? 1 : null,
    };
    return { metadata, text };
  }

  if (project.id === 9860000004) {
    return Array.from({ length: 101 }, (_, i) => {
      const number = i + 1;
      const review = number % 10 === 0 ? "Review required" : "Passed";
      return file(
        `dev-file-${100 + number}`,
        `Inspection ${String(number).padStart(3, "0")}.txt`,
        `Inspection ${number}\nSite: North\nDecision: ${review}\n`
      );
    });
  }
  if (!project.chat_sessions.length) return [];
  const notes = chats
    .filter((c) =>
      project.chat_sessions.some((s) => s.id === c.chat_session_id)
    )
    .flatMap((c) => [c.description, ...c.messages.map((m) => m.message)])
    .filter(Boolean)
    .join("\n\n");
  const files = [
    file(
      `dev-file-${project.id - 9860000000}`,
      project.name + " notes.txt",
      notes
    ),
  ];
  if (project.id === 9860000001)
    files.push(
      file(
        "dev-file-5",
        "Quarterly launch readiness and release communication plan with outstanding dependencies and owners.md",
        "# Launch readiness\n\n- Riley: verify the build\n- Jordan: publish docs\n- Sam: notify support",
        UserFileStatus.COMPLETED,
        "text/markdown"
      ),
      file(
        "dev-file-6",
        "Launch handoff.txt",
        "Send final notes on Friday.",
        UserFileStatus.PROCESSING
      )
    );
  if (project.id === 9860000002)
    files.push(
      file(
        metricsFile.id,
        metricsFile.name,
        metrics,
        UserFileStatus.COMPLETED,
        "text/csv",
        metricsFile.type
      ),
      file(
        "dev-file-7",
        "Interview transcript.txt",
        "I want better filtering.",
        UserFileStatus.INDEXING
      ),
      file("dev-file-8", "Unreadable export.txt", "", UserFileStatus.FAILED)
    );
  if (project.id === 9860000003)
    files.push(
      file(
        "dev-file-9",
        "Excluded notes.txt",
        "Retired diagrams",
        UserFileStatus.SKIPPED
      ),
      file(
        "dev-file-10",
        "Draft notes.txt",
        "Unfinished checklist",
        UserFileStatus.CANCELED
      )
    );
  return files;
}
