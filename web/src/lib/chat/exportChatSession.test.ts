import {
  BackendChatSession,
  BackendMessage,
  ChatSessionSharedStatus,
} from "@/app/app/types";
import type { Packet } from "@/app/app/services/streamingModels";
import { downloadFile } from "@/lib/download";
import { exportChatSession } from "./exportChatSession";
import { mentionCall } from "@tests/setup/agentTestUtils";

jest.mock("@/lib/download", () => ({
  downloadFile: jest.fn(),
}));

const mockedDownloadFile = downloadFile as jest.MockedFunction<
  typeof downloadFile
>;

function makeMessage(
  message_type: string,
  message: string,
  overrides: Partial<BackendMessage> = {}
): BackendMessage {
  return {
    message_id: 0,
    message_type,
    research_type: null,
    parent_message: null,
    latest_child_message: null,
    message,
    rephrased_query: null,
    context_docs: null,
    time_sent: "2026-01-01T00:00:00Z",
    overridden_model: "",
    alternate_assistant_id: null,
    chat_session_id: "session-1",
    citations: null,
    files: [],
    tool_call: null,
    current_feedback: null,
    sub_questions: [],
    comments: null,
    parentMessageId: null,
    refined_answer_improvement: null,
    is_agentic: null,
    preferred_response_id: null,
    model_display_name: null,
    is_multi_model_response: false,
    error: null,
    ...overrides,
  };
}

function makeSession(messages: BackendMessage[]): BackendChatSession {
  return {
    chat_session_id: "session-1",
    description: "",
    persona_id: 0,
    persona_name: "",
    messages,
    time_created: "2026-01-01T00:00:00Z",
    time_updated: "2026-01-01T00:00:00Z",
    shared_status: ChatSessionSharedStatus.Private,
    current_temperature_override: null,
    current_reasoning_effort_override: null,
    owner_name: null,
    packets: [],
  };
}

function mockFetchOk(session: BackendChatSession): void {
  global.fetch = jest.fn().mockResolvedValue({
    ok: true,
    json: async () => session,
  }) as unknown as typeof fetch;
}

/** Grab the `{ filename, content, mimeType }` of the single download call. */
function lastDownload(): {
  filename: string;
  content: string;
  mimeType?: string;
} {
  expect(mockedDownloadFile).toHaveBeenCalledTimes(1);
  const call = mockedDownloadFile.mock.calls[0];
  if (!call) {
    throw new Error("downloadFile was not called");
  }
  const [filename, opts] = call;
  if (!("content" in opts) || typeof opts.content !== "string") {
    throw new Error("expected content-based download");
  }
  return { filename, content: opts.content, mimeType: opts.mimeType };
}

/** The server's call that runs named agent `agentId`, with its answer
 * nested. `result` is the call's end: an answer, an error, or none (a stop
 * closed the call). */
beforeEach(() => {
  jest.clearAllMocks();
});

describe("exportChatSession", () => {
  const conversation = [
    makeMessage("user", "Hello there"),
    makeMessage("assistant", "Hi! How can I help?"),
  ];

  it("exports a plain-text transcript with a .txt filename", async () => {
    mockFetchOk(makeSession(conversation));

    await exportChatSession("session-1", "My Chat", "text");

    const { filename, content, mimeType } = lastDownload();
    expect(filename).toBe("My_Chat.txt");
    expect(mimeType).toBe("text/plain");
    expect(content).toBe(
      "My Chat\n\nUser:\nHello there\n\nAssistant:\nHi! How can I help?\n"
    );
  });

  it("exports a markdown transcript with a .md filename and headings", async () => {
    mockFetchOk(makeSession(conversation));

    await exportChatSession("session-1", "My Chat", "markdown");

    const { filename, content, mimeType } = lastDownload();
    expect(filename).toBe("My_Chat.md");
    expect(mimeType).toBe("text/markdown");
    expect(content).toBe(
      "# My Chat\n\n## User\n\nHello there\n\n## Assistant\n\nHi! How can I help?\n"
    );
  });

  it("exports an agent's answer under the agent's name", async () => {
    const session = makeSession([
      makeMessage("user", "Plan it", { message_id: 1 }),
      makeMessage("assistant", "Go in May.", {
        message_id: 2,
        parent_message: 1,
        persona_name: "Planner",
      }),
    ]);
    mockFetchOk(session);

    await exportChatSession("session-1", "Trip", "markdown");

    expect(lastDownload().content).toBe(
      "# Trip\n\n## User\n\nPlan it\n\n## Planner\n\nGo in May.\n"
    );
  });

  it("exports messages sent during a response before its answer", async () => {
    const session = makeSession([
      makeMessage("user", "Plan a trip"),
      makeMessage("assistant", "Take the train."),
    ]);
    const accepted: Packet = {
      placement: { turn_index: 1 },
      obj: {
        type: "user_message",
        id: "accepted",
        message: "Avoid flights",
        mentions: [],
      },
    };
    session.packets = [[accepted]];

    for (const format of ["text", "markdown"] as const) {
      jest.clearAllMocks();
      mockFetchOk(session);
      await exportChatSession("session-1", "Trip", format);
      const { content } = lastDownload();
      expect(content).toBe(
        format === "text"
          ? "Trip\n\nUser:\nPlan a trip\n\nUser:\nAvoid flights\n\nAssistant:\nTake the train.\n"
          : "# Trip\n\n## User\n\nPlan a trip\n\n## User\n\nAvoid flights\n\n## Assistant\n\nTake the train.\n"
      );
    }
  });

  it("exports each named agent's answer under its name, then the chat agent's text under its name", async () => {
    const session = makeSession([
      makeMessage("user", "@Budget @Travel plan it", {
        message_id: 1,
        mentions: [
          { type: "agent", persona_id: 7, name: "Budget" },
          { type: "agent", persona_id: 8, name: "Travel" },
        ],
      }),
      makeMessage(
        "assistant",
        "Budget:\nAt most 500.\n\nTravel:\nGo in May.\n\nPlan.",
        { message_id: 2, parent_message: 1, persona_name: "Planner" }
      ),
    ]);
    session.packets = [
      [
        ...mentionCall(0, 7, "At most 500."),
        ...mentionCall(1, 8, "Go in May."),
        {
          placement: { turn_index: 1, tab_index: 0 },
          obj: { type: "message_delta", content: "Plan." },
        },
      ],
    ];
    mockFetchOk(session);

    await exportChatSession("session-1", "Trip", "markdown");

    expect(lastDownload().content).toBe(
      "# Trip\n\n## User\n\n@Budget @Travel plan it\n\n## Budget\n\nAt most 500.\n\n## Travel\n\nGo in May.\n\n## Planner\n\nPlan.\n"
    );
  });

  it("leaves out the chat agent's text that a quiet end hides", async () => {
    const session = makeSession([
      makeMessage("user", "@Budget check it", {
        message_id: 1,
        mentions: [{ type: "agent", persona_id: 7, name: "Budget" }],
      }),
      makeMessage("assistant", "Budget:\nAt most 500.", {
        message_id: 2,
        parent_message: 1,
      }),
    ]);
    session.packets = [
      [
        ...mentionCall(0, 7, "At most 500."),
        // The step that ended the turn wrote text; the chat hides it.
        {
          placement: { turn_index: 1, tab_index: 0 },
          obj: { type: "message_delta", content: "Done." },
        },
        { placement: { turn_index: 0 }, obj: { type: "quiet_end" } },
      ],
    ];
    mockFetchOk(session);

    await exportChatSession("session-1", "Check", "markdown");

    expect(lastDownload().content).toBe(
      "# Check\n\n## User\n\n@Budget check it\n\n## Budget\n\nAt most 500.\n"
    );
  });

  it("after a quiet end, keeps input sent after a named answer and leaves out the text after it", async () => {
    const session = makeSession([
      makeMessage("user", "@Budget check it", {
        message_id: 1,
        mentions: [{ type: "agent", persona_id: 7, name: "Budget" }],
      }),
      makeMessage("assistant", "Budget:\nAt most 500.", {
        message_id: 2,
        parent_message: 1,
      }),
    ]);
    session.packets = [
      [
        ...mentionCall(0, 7, "At most 500."),
        {
          placement: { turn_index: 1 },
          obj: {
            type: "user_message",
            id: "input-1",
            message: "Also the dates.",
            mentions: [],
          },
        },
        {
          placement: { turn_index: 2, tab_index: 0 },
          obj: { type: "message_delta", content: "Done." },
        },
        { placement: { turn_index: 0 }, obj: { type: "quiet_end" } },
      ],
    ];
    mockFetchOk(session);

    await exportChatSession("session-1", "Check", "markdown");

    expect(lastDownload().content).toBe(
      "# Check\n\n## User\n\n@Budget check it\n\n## Budget\n\nAt most 500.\n\n## User\n\nAlso the dates.\n"
    );
  });

  it("exports input sent after a named answer between that answer and the chat agent's text", async () => {
    const session = makeSession([
      makeMessage("user", "@Budget plan it", {
        message_id: 1,
        mentions: [{ type: "agent", persona_id: 7, name: "Budget" }],
      }),
      makeMessage("assistant", "Budget:\nAt most 500.\n\nBook the hotel.", {
        message_id: 2,
        parent_message: 1,
      }),
    ]);
    session.packets = [
      [
        ...mentionCall(0, 7, "At most 500."),
        {
          placement: { turn_index: 1 },
          obj: {
            type: "user_message",
            id: "accepted",
            message: "Thanks.",
            mentions: [],
          },
        },
        {
          placement: { turn_index: 2, tab_index: 0 },
          obj: { type: "message_delta", content: "Book the hotel." },
        },
      ],
    ];
    mockFetchOk(session);

    await exportChatSession("session-1", "Trip", "text");

    expect(lastDownload().content).toBe(
      "Trip\n\nUser:\n@Budget plan it\n\nBudget:\nAt most 500.\n\nUser:\nThanks.\n\nAssistant:\nBook the hotel.\n"
    );
  });

  it("names an answer's agents from its own question, not from a later edit", async () => {
    const session = makeSession([
      makeMessage("user", "@Budget plan it", {
        message_id: 1,
        mentions: [{ type: "agent", persona_id: 7, name: "Budget" }],
      }),
      // An edit of the question, on another branch.
      makeMessage("user", "@Travel plan it", {
        message_id: 3,
        mentions: [{ type: "agent", persona_id: 8, name: "Travel" }],
      }),
      makeMessage("assistant", "Budget:\nAt most 500.", {
        message_id: 2,
        parent_message: 1,
      }),
    ]);
    session.packets = [mentionCall(0, 7, "At most 500.")];
    mockFetchOk(session);

    await exportChatSession("session-1", "Trip", "markdown");

    expect(lastDownload().content).toContain("## Budget\n\nAt most 500.");
  });

  it("exports a failed or a stopped agent under its name with a notice", async () => {
    const session = makeSession([
      makeMessage("user", "@Budget @Travel plan it", {
        message_id: 1,
        mentions: [
          { type: "agent", persona_id: 7, name: "Budget" },
          { type: "agent", persona_id: 8, name: "Travel" },
        ],
      }),
      makeMessage("assistant", "", { message_id: 2, parent_message: 1 }),
    ]);
    session.packets = [
      [...mentionCall(0, 7, "", "error"), ...mentionCall(1, 8, "Go in", null)],
    ];
    mockFetchOk(session);

    await exportChatSession("session-1", "Trip", "markdown");

    expect(lastDownload().content).toBe(
      "# Trip\n\n## User\n\n@Budget @Travel plan it\n\n## Budget\n\nBudget could not finish its answer.\n\n## Travel\n\nGo in\n\nStopped before the answer was complete.\n"
    );
  });

  it("omits system, tool-call, reminder, agent-results, and empty messages", async () => {
    mockFetchOk(
      makeSession([
        makeMessage("system", "you are a helpful assistant"),
        makeMessage("user", "Question?"),
        makeMessage("tool_call_response", "{...}"),
        makeMessage("assistant", "Answer."),
        makeMessage("user_reminder", "reminder"),
        makeMessage("agent_results", "Subagent results"),
        makeMessage("assistant", "   "),
      ])
    );

    await exportChatSession("session-1", "Chat", "text");

    const { content } = lastDownload();
    expect(content).toBe("Chat\n\nUser:\nQuestion?\n\nAssistant:\nAnswer.\n");
  });

  it("sanitizes unsafe characters in the filename", async () => {
    mockFetchOk(makeSession(conversation));

    await exportChatSession("session-1", "a/b: report? <v2>", "text");

    expect(lastDownload().filename).toBe("a_b__report___v2_.txt");
  });

  it("falls back to the default chat name when the name is blank", async () => {
    mockFetchOk(makeSession(conversation));

    await exportChatSession("session-1", "   ", "markdown");

    const { filename, content } = lastDownload();
    expect(filename).toBe("New_Chat.md");
    expect(content.startsWith("# New Chat\n")).toBe(true);
  });

  it("throws and does not download when the fetch fails", async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: false,
      status: 404,
    }) as unknown as typeof fetch;

    await expect(exportChatSession("missing", "Chat", "text")).rejects.toThrow(
      "Failed to fetch chat session: 404"
    );
    expect(mockedDownloadFile).not.toHaveBeenCalled();
  });
});
