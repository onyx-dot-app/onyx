import {
  ChatFileType,
  ChatSessionSharedStatus,
  toChatSession,
  type BackendChatSession,
  type BackendMessage,
} from "@/app/app/types";
import { StopReason, type Packet } from "@/app/app/services/streamingModels";
import type { Project } from "@/lib/projects/types";
import { ValidSources } from "@/lib/connectors/types/source";
import type { OnyxDocument } from "@/lib/search/types";

const source: OnyxDocument = {
  document_id: "dev-handbook",
  semantic_identifier: "Release handbook",
  link: "https://example.com/handbook",
  source_type: ValidSources.GoogleDrive,
  blurb: "A release needs a successful smoke test and a named support contact.",
  boost: 0,
  hidden: false,
  score: 0.98,
  chunk_ind: 0,
  match_highlights: [],
  metadata: {},
  updated_at: null,
  is_internet: false,
};
const end = { type: "section_end" } as const;
type Step = Packet["obj"][];
const search: Step = [
  { type: "search_tool_start" },
  {
    type: "search_tool_queries_delta",
    queries: ["release readiness checklist", "support coverage"],
  },
  { type: "search_tool_documents_delta", documents: [source] },
  end,
];
const reasoning: Step = [
  { type: "reasoning_start" },
  {
    type: "reasoning_delta",
    reasoning:
      "Compare this week’s totals with the previous week. Separate the change in volume from the change in conversion rate.",
  },
  { type: "reasoning_done" },
  end,
];
const approval: Step = [
  {
    type: "tool_approval_request",
    approval_id: "dev-review",
    tool_call_id: "dev-draft",
    tool_name: "send_message",
    display_name: "Send message",
    arguments: { channel: "launch", message: "Ready to ship" },
    agent_name: null,
  },
];

interface Turn {
  question: string;
  answer: string;
  steps?: Step[];
  files?: BackendMessage["files"];
  alternative?: string;
  compare?: boolean;
  error?: string;
  stop?: StopReason;
}
interface Example extends Turn {
  name: string;
  followups?: Turn[];
}
export const metrics =
  "week,signups,activations\n1,100,72\n2,100,78\n3,100,84\n";
const examples: Example[] = [
  {
    name: "Launch checklist",
    question: "What’s left before Friday’s launch?",
    answer:
      "## Launch readiness\n\nTwo tasks remain before **Friday’s release**.\n\n| Task | Owner | Status |\n| --- | --- | --- |\n| Run browser checks | Design | Complete |\n| Update examples | Docs | In review |\n| Publish build | Engineering | Pending |\n\nAfter approval, share the release notes with the team.",
  },
  {
    name: "Search with citations",
    question: "Which release checks are mandatory?",
    steps: [search],
    answer:
      "The release handbook requires a **passing smoke test** and a **named support contact**. [1]\n\nRecord both in the release notes before handing off to support.",
  },
  {
    name: "Revenue analysis",
    question: "How did signups change week over week?",
    steps: [
      reasoning,
      [
        {
          type: "code_mode_start",
          code: "print((156 - 120) / 120)",
          cell_id: 1,
        },
        {
          type: "code_mode_delta",
          stdout: "0.3",
          status: "completed",
          cell_id: 1,
          duration_seconds: 0.4,
        },
        end,
      ],
    ],
    answer:
      "Signups grew **30%**, from 120 to 156.\n\n$$\\frac{156-120}{120}\\times 100 = 30\\%$$\n\nThat is 36 additional signups.",
  },
  {
    name: "Debug a failing test",
    question: "Find the failing assertion and fix the rounding.",
    steps: [
      [
        { type: "exec_command_start", cmd: "pytest -q", workdir: "/workspace" },
        { type: "exec_output_delta", text: "Expected 19.96, got 19.959999999" },
        {
          type: "exec_end",
          exit_code: 1,
          completion: "exited",
          session_id: null,
          wall_time_seconds: 1.4,
          truncated: false,
          output: "1 failed, 42 passed",
          error: null,
        },
        end,
      ],
      [
        {
          type: "apply_patch_start",
          tool_name: "apply_patch",
          patch:
            "*** Begin Patch\n*** Update File: price.py\n@@\n-return total\n+return round(total, 2)\n*** End Patch",
        },
        {
          type: "apply_patch_end",
          files: [{ path: "price.py", change: "update", move_path: null }],
          error: null,
        },
        end,
      ],
    ],
    answer:
      "Rounded the final amount to cents.\n\n```python\ndef subtotal(items):\n    total = sum(item.price for item in items)\n    return round(total, 2)\n```\n\nThe failing case now returns `19.96`.",
  },
  {
    name: "Issue tracker lookup",
    question: "When is the keyboard navigation fix due?",
    steps: [
      [
        {
          type: "custom_tool_start",
          tool_name: "get_issue",
          display_name: "Get issue",
          tool_id: 7,
        },
        {
          type: "custom_tool_args",
          tool_name: "get_issue",
          tool_args: { id: "UI-204" },
        },
        {
          type: "custom_tool_delta",
          tool_name: "get_issue",
          tool_id: 7,
          response_type: "text",
          data: "UI-204 · In review · Thursday",
        },
        end,
      ],
    ],
    answer:
      "**UI-204** is in review. The team expects to merge it on Thursday, ahead of the Friday release.",
  },
  {
    name: "Compare two models",
    question: "Write a one-line launch announcement.",
    answer:
      "Meet the new workspace. Find your team’s answers without leaving chat.",
    compare: true,
    alternative:
      "Your files, tools, and conversations now share one searchable home.",
  },
  {
    name: "Regenerated answer",
    question: "Suggest a headline for the release notes.",
    answer: "A faster way to work across your tools",
    alternative: "Find the answer. Take the next step.",
  },
  {
    name: "Approval requested",
    question: "Send a launch update to the team.",
    steps: [approval],
    answer: "",
    stop: StopReason.AWAITING_USER,
  },
  {
    name: "Rejected action",
    question: "Did the message go out?",
    steps: [
      [
        ...approval,
        {
          type: "tool_approval_resolved",
          approval_id: "dev-review",
          outcome: "rejected",
        },
        end,
      ],
    ],
    answer: "No. The request was declined and the message is still a draft.",
  },
  {
    name: "Clarifying question",
    question: "Plan the next usability study.",
    steps: [
      [
        {
          type: "tool_question_request",
          question_request_id: "dev-study",
          tool_call_id: "dev-ask",
          agent_name: null,
          questions: [
            {
              id: "audience",
              header: "Audience",
              question: "Who should participate?",
              multi_select: false,
              options: [
                {
                  label: "New users",
                  description: "Measure first impressions.",
                },
                {
                  label: "Power users",
                  description: "Test advanced workflows.",
                },
              ],
            },
          ],
        },
      ],
    ],
    answer: "",
    stop: StopReason.AWAITING_USER,
  },
  {
    name: "Release dashboard",
    question: "Show weekly onboarding progress.",
    steps: [
      [
        {
          type: "show_widget_start",
          title: "onboarding_progress",
          widget_code:
            "<h3>Onboarding completion</h3><progress max='100' value='84'></progress> 84%<p>Up 12 points this week</p>",
          complete: true,
        },
        end,
      ],
    ],
    answer: "Completion reached **84%**, up from 72% last week.",
  },
  {
    name: "Research plan",
    question: "Investigate why trial users don’t return.",
    steps: [
      [
        { type: "deep_research_plan_start" },
        {
          type: "deep_research_plan_delta",
          content:
            "1. Segment trials by activation.\n2. Review interviews.\n3. Compare week-one retention.",
        },
        end,
      ],
      search,
    ],
    answer:
      "## Findings\n\nMost drop-off occurs **before the first successful search**.\n\n- Add a guided example.\n- Show indexing progress.\n- Measure return visits after 7 days.",
  },
  {
    name: "Saved preferences",
    question: "Remember that I prefer short release notes.",
    steps: [
      [
        { type: "memory_tool_start", command: "view", path: "/memories" },
        {
          type: "memory_tool_delta",
          command: "view",
          path: "/memories",
          changed: false,
        },
        end,
      ],
    ],
    answer:
      "Your notes already specify short summaries. I’ll put the user-visible changes first.",
  },
  {
    name: "Stopped generation",
    question: "Draft a long-form incident review.",
    answer:
      "## Incident review\n\nAt 09:15, the first alerts showed elevated latency. The team began investigating the connection pool and",
    stop: StopReason.USER_CANCELLED,
  },
  {
    name: "Provider error",
    question: "Summarize this week’s support queue.",
    answer: "I grouped the tickets by product area.",
    error: "The provider reached its request limit. Try again in a minute.",
  },
  {
    name: "Tool failure",
    question: "Read the incident timeline.",
    steps: [
      [
        {
          type: "custom_tool_start",
          tool_name: "timeline",
          display_name: "Read incident",
          tool_id: 8,
        },
        {
          type: "custom_tool_delta",
          tool_name: "timeline",
          tool_id: 8,
          response_type: "error",
          error: {
            is_auth_error: false,
            is_unreachable: true,
            message: "Service unavailable",
            status_code: 503,
          },
        },
        end,
      ],
    ],
    answer:
      "The incident tracker is unavailable. I can summarize the timeline if you paste the incident notes here.",
  },
  {
    name: "Long conversation",
    question: "Review our onboarding study.",
    answer: "I’ll summarize the observations by participant.",
    followups: Array.from({ length: 18 }, (_, i) => ({
      question: `What happened in session ${i + 1}?`,
      answer: `**Participant ${i + 1}** completed ${3 + (i % 3)} of 5 steps.\n\n> ${["I expected to find search in the sidebar.", "I wanted an example before connecting my accounts.", "The keyboard shortcuts saved me time."][i % 3]}\n\nNext, compare the time to first answer with the previous cohort.`,
    })),
  },
  {
    name: "Multilingual layout",
    question: "Translate our welcome message into Arabic, Japanese and German.",
    answer:
      "### العربية\nمرحبًا بك في مساحة العمل. اطرح سؤالك الأول للبدء.\n\n### 日本語\nワークスペースへようこそ。最初の質問を入力してください。\n\n### Deutsch\nWillkommen im Arbeitsbereich. Stelle deine erste Frage.",
  },
  {
    name: "Published spreadsheet",
    question: "Export the weekly metrics as a CSV.",
    steps: [
      [
        {
          type: "publish_files_start",
          files: [{ path: "metrics.csv", title: "Weekly metrics" }],
          description: "Export onboarding metrics",
        },
        {
          type: "publish_files_end",
          files: [
            {
              file_id: "dev-file-0",
              name: "metrics.csv",
              title: "Weekly metrics",
              path: "/workspace/metrics.csv",
              display_path: "metrics.csv",
              size: metrics.length,
              mime_type: "text/csv",
              artifact_id: null,
              version: null,
              thumbnail_file_id: null,
            },
          ],
          error: null,
        },
        end,
      ],
    ],
    answer:
      "The file includes signups and activations for the past three weeks. Activation rose from **72% to 84%**.",
  },
  {
    name: "Image generation",
    question: "Show me a dark logo option for the Onyx presentation.",
    steps: [
      [
        { type: "image_generation_start" },
        {
          type: "image_generation_final",
          images: [
            {
              file_id: "dev-file-4",
              url: "/logo-dark.png",
              revised_prompt: "Onyx logo on a dark background",
            },
          ],
        },
        end,
      ],
    ],
    answer: "Here is the dark version for your slide deck.",
  },
  {
    name: "Formulas and code",
    question: "Explain cosine similarity and show a Python implementation.",
    steps: [reasoning],
    answer:
      "For nonzero vectors, divide the dot product by both lengths.\n\n$$\\cos(\\theta) = \\frac{a \\cdot b}{\\|a\\| \\, \\|b\\|}$$\n\n```python\nimport numpy as np\n\ndef cosine(a, b):\n    return np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b))\n```\n\nIdentical vectors score **1** and orthogonal vectors score **0**.",
  },
  {
    name: "Multi-step investigation",
    question: "Check the launch policy and draft a status update.",
    steps: [reasoning, search],
    answer:
      "Support coverage is confirmed. The smoke test is still pending. [1]",
    followups: [
      {
        question: "Send the team a reminder.",
        steps: [approval],
        answer: "I’ll wait for approval before sending the reminder.",
      },
    ],
  },
  {
    name: "Read an attachment",
    question: "Which week in this file had the highest activation?",
    files: [
      { id: "dev-file-0", type: ChatFileType.TABULAR, name: "metrics.csv" },
    ],
    steps: [
      [
        { type: "file_reader_start" },
        {
          type: "file_reader_result",
          file_id: "dev-file-0",
          file_name: "metrics.csv",
          start_char: 0,
          end_char: metrics.length,
          total_chars: metrics.length,
          preview_start: metrics,
          preview_end: "",
        },
        end,
      ],
    ],
    answer:
      "Week 3 had the highest activation rate. **84 of 100** people activated, up 12 percentage points from week 1.",
  },
  {
    name: "Read a web page",
    question: "Check https://example.com/handbook for the release policy.",
    steps: [
      [
        { type: "open_url_start" },
        { type: "open_url_urls", urls: ["https://example.com/handbook"] },
        { type: "open_url_documents", documents: [source] },
        end,
      ],
    ],
    answer: "The handbook requires a smoke test and a named support contact.",
  },
  {
    name: "Database query",
    question: "Find the support requirements in our indexed documents.",
    steps: [
      [
        {
          type: "postgres_tool_start",
          query: { table: "documents", limit: 5 },
        },
        { type: "postgres_tool_documents", documents: [source] },
        end,
      ],
    ],
    answer:
      "The release handbook asks the team to name a support contact before shipping.",
  },
  {
    name: "Python execution",
    question:
      "What is the median time to resolve these tickets in hours? 2, 3, 4, 5, 70",
    steps: [
      [
        {
          type: "python_tool_start",
          code: "from statistics import median\nprint(median([2, 3, 4, 5, 70]))",
        },
        {
          type: "python_tool_delta",
          stdout: "4",
          stderr: "",
          file_ids: [],
          exit_code: 0,
        },
        end,
      ],
    ],
    answer:
      "The median is **4 hours**. One long ticket brings the mean to 16.8 hours.",
  },
  {
    name: "Research with an agent",
    question: "Investigate how support coverage affects our release.",
    steps: [
      [
        {
          type: "research_agent_start",
          research_task: "Check the release handbook for the support policy.",
        },
        end,
      ],
      search,
      [
        { type: "intermediate_report_start" },
        {
          type: "intermediate_report_delta",
          content:
            "The team must name a support contact. The policy does not set a minimum shift length.",
        },
        end,
      ],
    ],
    answer:
      "## Support coverage\n\nA named support contact is mandatory. [1] Ask the launch lead to confirm who will cover each time zone.",
  },
  {
    name: "Approved action",
    question: "Tell the launch channel we are ready.",
    steps: [
      [
        ...approval,
        {
          type: "tool_approval_resolved",
          approval_id: "dev-review",
          outcome: "approved",
        },
        end,
      ],
    ],
    answer: "The launch channel received your update.",
  },
];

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
    question.files = turn.files ?? [];
    const steps = turn.steps ?? [];
    const docs = steps.includes(search) ? [source] : [];
    for (const [variant, text] of [
      turn.answer,
      ...(turn.alternative ? [turn.alternative] : []),
    ].entries()) {
      const answer = append("assistant", question, text);
      answer.model_display_name = variant ? "Model B" : "Model A";
      answer.overridden_model = answer.model_display_name;
      answer.is_multi_model_response = !!turn.compare;
      answer.error = turn.error ?? null;
      answer.context_docs = docs;
      if (docs.length) answer.citations = { 1: source.document_id };
      const groups: Step[] = [...steps];
      if (text)
        groups.push([
          {
            type: "message_start",
            id: String(answer.message_id),
            content: "",
            final_documents: docs,
          },
          ...(docs.length
            ? [
                {
                  type: "citation_info" as const,
                  citation_number: 1,
                  document_id: source.document_id,
                },
              ]
            : []),
          { type: "message_delta", content: text },
          { type: "message_end" },
        ]);
      groups.push([
        { type: "stop", stop_reason: turn.stop ?? StopReason.FINISHED },
      ]);
      packets.push(
        groups.flatMap((group, turn_index) =>
          group.map((obj) => ({ placement: { turn_index }, obj }))
        )
      );
      parent = answer;
    }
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
  const chats = [...examples, ...projectChats].map((example, index) =>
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
        .slice(examples.length + i * 2, examples.length + (i + 1) * 2)
        .map((session) => ({ ...session, project_id: id })),
    };
  });
  return { chats, sessions: sessions.slice(0, examples.length), projects };
}
