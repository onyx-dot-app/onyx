import {
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import ToolQuestionCard from "@/lib/timeline/chat/message/messageComponents/ToolQuestionCard";
import { STEP_ICONS } from "@/lib/timeline/icons";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import {
  PENDING_QUESTION,
  type ToolQuestionStatus,
} from "@/lib/chat/toolQuestions";
import {
  PacketType,
  type ToolQuestionRequest,
} from "@/app/app/services/streamingModels";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { followChatStream } from "@/lib/chat/settleChatSession";
import { readChatSessionStatus } from "@/lib/chat/sessionReadiness";
import type { ChatStream } from "@/app/app/types";

jest.mock("@/lib/chat/settleChatSession", () => ({
  ...jest.requireActual("@/lib/chat/settleChatSession"),
  followChatStream: jest.fn(),
}));
jest.mock("@/lib/chat/sessionReadiness", () => ({
  fetchSettledChatSession: jest.fn(),
  readChatSessionStatus: jest.fn(),
  waitForChatResponseEnd: jest.fn(),
}));

const continuation: ChatStream = { stream_id: 900, response_ids: [82] };

const request: ToolQuestionRequest = {
  type: PacketType.TOOL_QUESTION_REQUEST,
  agent_name: null,
  question_request_id: "question-1",
  tool_call_id: "call-1",
  questions: [
    {
      id: "scope",
      header: "Scope",
      question: "Which files should I change?",
      options: [
        { label: "All files (Recommended)", description: "Every file." },
        { label: "Docs", description: "Only the docs." },
      ],
      multi_select: false,
    },
  ],
};

const threeQuestions: ToolQuestionRequest = {
  ...request,
  question_request_id: "question-2",
  questions: [
    request.questions[0]!,
    {
      id: "format",
      header: "Format",
      question: "How should the notes look?",
      options: [
        { label: "Bullets", description: "" },
        { label: "Prose", description: "" },
      ],
      multi_select: false,
    },
    {
      id: "tone",
      header: "Tone",
      question: "Which tone fits?",
      options: [
        { label: "Formal", description: "" },
        { label: "Casual", description: "" },
      ],
      multi_select: false,
    },
  ],
};

/** A waiting card as the trailing region renders it: an answer this client
 * sent decides its status. */
function Harness({ questions = request }: { questions?: ToolQuestionRequest }) {
  const status = useToolRequestUi((state) =>
    state.localAnswers.get(questions.question_request_id)
  );
  return (
    <ToolQuestionCard
      question={{
        turnIndex: 1,
        request: questions,
        status: status ?? PENDING_QUESTION,
      }}
    />
  );
}

function respond(status: number, body: unknown) {
  return jest
    .spyOn(global, "fetch")
    .mockResolvedValue(new Response(JSON.stringify(body), { status }));
}

beforeEach(() => {
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  useChatSessionStore.setState({
    sessions: new Map(),
    currentSessionId: "session",
  });
  jest.mocked(followChatStream).mockReset();
  jest.mocked(readChatSessionStatus).mockReset();
});
afterEach(() => jest.restoreAllMocks());

test("the Other note is one of the choices and the answer follows the continuation", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "question-1",
    continuation,
  });
  const user = setupUser();
  render(<Harness />);

  const submit = screen.getByRole("button", { name: "Submit" });
  expect(submit).toBeDisabled();
  // One question needs no pages.
  expect(screen.queryByRole("button", { name: "Back" })).toBeNull();
  expect(screen.queryByText(/^Question \d of/)).toBeNull();
  // Options keep the model's order, recommended first.
  expect(
    screen.getAllByRole("radio").map((option) => option.textContent)
  ).toEqual(["All files (Recommended)Every file.", "DocsOnly the docs."]);

  const docs = screen.getByRole("radio", { name: /^Docs/ });
  const other = screen.getByRole("textbox", { name: "Other answer to Scope" });
  await user.click(docs);
  await user.type(other, "Docs and the README");
  expect(docs).toHaveAttribute("aria-checked", "false");
  await user.click(docs);
  expect(other).toHaveValue("");
  await user.type(other, "Docs and the README");
  await user.click(submit);

  await waitFor(() =>
    expect(followChatStream).toHaveBeenCalledWith(
      "session",
      continuation,
      expect.any(String)
    )
  );
  const [url, init] = fetchSpy.mock.calls[0]!;
  expect(url).toBe("/api/chat/question-requests/question-1/answers");
  expect(JSON.parse(String(init?.body))).toEqual({
    answers: [
      {
        question_id: "scope",
        option_labels: [],
        user_note: "Docs and the README",
      },
    ],
  });
  expect(screen.getByRole("status")).toHaveTextContent("Answered 1 question");
  await user.click(
    screen.getByRole("button", { name: "Expand Answered 1 question" })
  );
  expect(screen.getByText("Docs and the README")).toBeVisible();
});

test("a multi-select question takes several options and a note", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "question-3",
    continuation,
  });
  const user = setupUser();
  render(
    <Harness
      questions={{
        ...request,
        question_request_id: "question-3",
        questions: [
          {
            id: "channels",
            header: "Channels",
            question: "Where should the update go?",
            options: [
              { label: "Email", description: "" },
              { label: "Slack", description: "" },
              { label: "Wiki", description: "" },
            ],
            multi_select: true,
          },
        ],
      }}
    />
  );

  expect(screen.getByText("Choose all that apply.")).toBeInTheDocument();
  expect(screen.queryByRole("radio")).toBeNull();
  const wiki = screen.getByRole("checkbox", { name: "Wiki" });
  const slack = screen.getByRole("checkbox", { name: "Slack" });
  const email = screen.getByRole("checkbox", { name: "Email" });
  await user.click(wiki);
  await user.click(slack);
  await user.click(email);
  // A second click clears an option; the note keeps the others.
  await user.click(slack);
  await user.type(
    screen.getByRole("textbox", { name: "Other answer to Channels" }),
    "Teams too"
  );
  expect(
    [email, slack, wiki].map((option) => option.getAttribute("aria-checked"))
  ).toEqual(["true", "false", "true"]);
  await user.click(screen.getByRole("button", { name: "Submit" }));

  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  const [, init] = fetchSpy.mock.calls[0]!;
  // The chosen options keep the question's order.
  expect(JSON.parse(String(init?.body))).toEqual({
    answers: [
      {
        question_id: "channels",
        option_labels: ["Email", "Wiki"],
        user_note: "Teams too",
      },
    ],
  });
  await user.click(
    screen.getByRole("button", { name: "Expand Answered 1 question" })
  );
  expect(screen.getByText("Email and Wiki (Teams too)")).toBeVisible();
});

test("each option of a multi-select question shows whether it is chosen with a mark", async () => {
  const user = setupUser();
  render(
    <Harness
      questions={{
        ...request,
        question_request_id: "question-5",
        questions: [
          {
            id: "channels",
            header: "Channels",
            question: "Where should the update go?",
            options: [
              { label: "Email", description: "" },
              { label: "Wiki", description: "" },
            ],
            multi_select: true,
          },
        ],
      }}
    />
  );

  const email = screen.getByRole("checkbox", { name: "Email" });
  const mark = () => email.querySelector("svg")?.innerHTML;
  const unchecked = mark();
  expect(unchecked).toBeDefined();
  await user.click(email);
  expect(mark()).toBeDefined();
  expect(mark()).not.toEqual(unchecked);
});

test("a saved question that repeats a label sends that label once", async () => {
  const consoleError = jest.spyOn(console, "error");
  const fetchSpy = respond(200, {
    question_request_id: "question-4",
    continuation,
  });
  const user = setupUser();
  render(
    <Harness
      questions={{
        ...request,
        question_request_id: "question-4",
        questions: [
          {
            id: "cadence",
            header: "Cadence",
            question: "How often?",
            options: [
              { label: "Weekly", description: "" },
              { label: "Weekly", description: "" },
              { label: "Daily", description: "" },
            ],
            multi_select: true,
          },
        ],
      }}
    />
  );

  await user.click(screen.getAllByRole("checkbox", { name: "Weekly" })[0]!);
  await user.click(screen.getByRole("button", { name: "Submit" }));

  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  const [, init] = fetchSpy.mock.calls[0]!;
  expect(JSON.parse(String(init?.body))).toEqual({
    answers: [
      { question_id: "cadence", option_labels: ["Weekly"], user_note: null },
    ],
  });
  expect(consoleError.mock.calls.flat().join("\n")).not.toMatch(/same key/);
});

test("each checkbox of a multi-select question is a tab stop that Space or Enter toggles", async () => {
  const user = setupUser();
  render(
    <Harness
      questions={{
        ...request,
        question_request_id: "question-4",
        questions: [
          {
            id: "channels",
            header: "Channels",
            question: "Where should the update go?",
            options: [
              { label: "Email", description: "" },
              { label: "Slack", description: "" },
            ],
            multi_select: true,
          },
        ],
      }}
    />
  );

  expect(
    screen.getByRole("group", { name: "Where should the update go?" })
  ).toHaveAccessibleDescription("Choose all that apply.");
  const email = screen.getByRole("checkbox", { name: "Email" });
  const slack = screen.getByRole("checkbox", { name: "Slack" });
  email.focus();
  await user.keyboard(" ");
  await user.tab();
  expect(slack).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(
    [email, slack].map((option) => option.getAttribute("aria-checked"))
  ).toEqual(["true", "true"]);
  await user.keyboard("{ArrowUp}");
  expect(slack).toHaveFocus();
  await user.keyboard(" ");
  expect(slack).toHaveAttribute("aria-checked", "false");
  expect(email).toHaveAttribute("aria-checked", "true");
  for (const key of ["Enter", " "]) {
    fireEvent.keyDown(slack, { key, repeat: true });
    expect(slack).toHaveAttribute("aria-checked", "false");
  }
});

test("a question that no longer waits shows so and reads the chat status", async () => {
  respond(409, { detail: "This question was already answered" });
  jest.mocked(readChatSessionStatus).mockResolvedValue({
    is_processing: true,
    current_stream: continuation,
    has_active_subagents: false,
    has_startable_input: false,
    latest_response_id: 82,
    approvals_version: "2",
  });
  const user = setupUser();
  render(<Harness />);

  await user.type(
    screen.getByRole("textbox", { name: "Other answer to Scope" }),
    "Only tests"
  );
  await user.click(screen.getByRole("button", { name: "Submit" }));

  await waitFor(() =>
    expect(screen.getByRole("status")).toHaveTextContent("No longer waiting")
  );
  expect(followChatStream).toHaveBeenCalledWith(
    "session",
    continuation,
    expect.any(String)
  );
});

test("the options are one tab stop that arrow keys and Space choose from", async () => {
  const user = setupUser();
  render(<Harness />);
  const [first, second] = screen.getAllByRole("radio");

  // Without a choice, the first option is the group's one tab stop.
  expect(first).toHaveAttribute("tabindex", "0");
  expect(second).toHaveAttribute("tabindex", "-1");
  await user.tab();
  expect(first).toHaveFocus();
  await user.keyboard(" ");
  expect(first).toHaveAttribute("aria-checked", "true");

  await user.keyboard("{ArrowDown}");
  expect(second).toHaveFocus();
  expect(second).toHaveAttribute("aria-checked", "true");
  expect(second).toHaveAttribute("tabindex", "0");
  expect(first).toHaveAttribute("tabindex", "-1");

  await user.keyboard("{ArrowDown}");
  expect(first).toHaveFocus();
  expect(first).toHaveAttribute("aria-checked", "true");

  await user.keyboard("{End}");
  expect(second).toHaveAttribute("aria-checked", "true");
  await user.keyboard("{Home}");
  await user.keyboard("{Enter}");
  expect(first).toHaveAttribute("aria-checked", "true");
  expect(screen.getByRole("button", { name: "Submit" })).toBeEnabled();

  // Tab leaves the group for Other and then for Submit; only typing in
  // Other clears the option.
  await user.tab();
  expect(
    screen.getByRole("textbox", { name: "Other answer to Scope" })
  ).toHaveFocus();
  await user.tab();
  expect(screen.getByRole("button", { name: "Submit" })).toHaveFocus();
  expect(first).toHaveAttribute("aria-checked", "true");
  expect(screen.getByRole("button", { name: "Submit" })).toBeEnabled();
});

test("each question has its own page, and the choices stay across pages", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "question-2",
    continuation,
  });
  const user = setupUser();
  render(<Harness questions={threeQuestions} />);
  const back = screen.getByRole("button", { name: "Back" });

  expect(screen.getByText("Question 1 of 3")).toBeInTheDocument();
  expect(screen.getByText("Which files should I change?")).toBeInTheDocument();
  expect(screen.queryByText("How should the notes look?")).toBeNull();
  expect(back).toBeDisabled();
  await user.click(screen.getByRole("radio", { name: /^Docs/ }));

  // Next moves on without an answer; it does not submit.
  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(screen.getByText("Question 2 of 3")).toBeInTheDocument();
  expect(screen.getByText("How should the notes look?")).toBeInTheDocument();
  expect(screen.getByRole("group", { name: "Format" })).toHaveFocus();
  expect(screen.queryByText("Which files should I change?")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Next" }));

  // The last page submits, but only once every question has an answer.
  expect(screen.getByText("Question 3 of 3")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
  expect(screen.getByRole("button", { name: "Submit" })).toBeDisabled();
  expect(
    screen.getByText("Answer questions 2 and 3 to submit.")
  ).toBeInTheDocument();
  expect(screen.getByRole("group", { name: "Tone" })).toHaveFocus();
  expect(
    screen.getByRole("button", { name: "Submit" })
  ).toHaveAccessibleDescription("Answer questions 2 and 3 to submit.");
  await user.click(screen.getByRole("radio", { name: "Formal" }));
  expect(screen.getByText("Answer question 2 to submit.")).toBeInTheDocument();

  await user.click(back);
  await user.type(
    screen.getByRole("textbox", { name: "Other answer to Format" }),
    "A table"
  );
  await user.click(back);
  expect(back).toBeDisabled();
  expect(screen.getByRole("group", { name: "Scope" })).toHaveFocus();
  expect(screen.getByRole("radio", { name: /^Docs/ })).toHaveAttribute(
    "aria-checked",
    "true"
  );
  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(
    screen.getByRole("textbox", { name: "Other answer to Format" })
  ).toHaveValue("A table");
  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(screen.getByRole("radio", { name: "Formal" })).toHaveAttribute(
    "aria-checked",
    "true"
  );
  expect(screen.queryByText(/Answer question/)).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Submit" }));

  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  const [, init] = fetchSpy.mock.calls[0]!;
  expect(JSON.parse(String(init?.body))).toEqual({
    answers: [
      { question_id: "scope", option_labels: ["Docs"], user_note: null },
      { question_id: "format", option_labels: [], user_note: "A table" },
      { question_id: "tone", option_labels: ["Formal"], user_note: null },
    ],
  });
  // The record's title counts the answers; its body pairs each with its question.
  await user.click(
    screen.getByRole("button", { name: "Expand Answered 3 questions" })
  );
  expect(screen.getByText("How should the notes look?")).toBeVisible();
  expect(screen.getByText("A table")).toBeVisible();
});

describe("record", () => {
  function renderRecord(status: ToolQuestionStatus) {
    return render(
      <ToolQuestionCard question={{ turnIndex: 1, request, status }} />
    );
  }

  test("an answered question is a step titled with the answer count that opens onto the question and its answer", async () => {
    const user = setupUser();
    renderRecord({
      kind: "answered",
      answers: [
        {
          question_id: "scope",
          option_labels: ["Docs"],
          user_note: "and the README",
        },
      ],
      message: null,
    });

    const title = "Answered 1 question";
    expect(screen.getByRole("status")).toHaveTextContent(title);
    const toggle = screen.getByRole("button", { name: `Expand ${title}` });
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Which files should I change?")).toBeVisible();
    expect(screen.getByText("Docs (and the README)")).toBeVisible();
  });

  function iconMarkup(Icon: (typeof STEP_ICONS)[keyof typeof STEP_ICONS]) {
    const view = render(<Icon />);
    const markup = view.container.querySelector("svg")?.innerHTML;
    view.unmount();
    return markup;
  }

  test.each([
    [
      "answered in the chat",
      { kind: "answered", answers: null, message: "Only the docs" },
      "Answered in the chat",
      STEP_ICONS.request,
    ],
    ["cancelled", { kind: "cancelled" }, "Not answered", STEP_ICONS.stopped],
    ["closed", { kind: "closed" }, "No longer waiting", STEP_ICONS.stopped],
  ] satisfies [
    string,
    ToolQuestionStatus,
    string,
    (typeof STEP_ICONS)[keyof typeof STEP_ICONS],
  ][])(
    "a question %s is a step titled with its outcome that opens onto the question",
    async (_, status, outcome, icon) => {
      const user = setupUser();
      const expectedIcon = iconMarkup(icon);
      renderRecord(status);

      expect(screen.getByRole("status")).toHaveTextContent(outcome);
      const toggle = screen.getByRole("button", { name: `Expand ${outcome}` });
      // Only an answered question shows the question icon of a done step.
      expect(expectedIcon).toBeTruthy();
      expect(
        screen.getByTestId("tool-question-card").querySelector("svg")?.innerHTML
      ).toBe(expectedIcon);
      await user.click(toggle);
      expect(screen.getByText("Which files should I change?")).toBeVisible();
    }
  );
});

const form: ToolQuestionRequest = {
  ...request,
  question_request_id: "form-1",
  elicitation: {
    server_name: "Google Workspace · Gmail",
    message:
      "**Send a message** to [Ann](https://evil.example) ![x](https://evil.example/x.png)",
  },
  questions: [
    {
      id: "approval_choice",
      header: "Approval ch…",
      question: "Approval choice",
      options: [
        { label: "Allow once", description: "" },
        { label: "Allow always", description: "" },
        { label: "Allow for this file", description: "" },
        { label: "Allow for this owner", description: "" },
        { label: "Allow for this audience", description: "" },
        { label: "Deny", description: "" },
      ],
      multi_select: false,
      defaults: ["Deny"],
    },
    {
      id: "note",
      header: "Note",
      question: "Note",
      description: "A note for the owner",
      options: [],
      multi_select: false,
      input: { type: "string", max_length: 20 },
      optional: true,
    },
  ],
};

test("an MCP server's form names the server, shows its message and has no Other answer", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "form-1",
    continuation,
  });
  const user = setupUser();
  render(<Harness questions={form} />);

  expect(
    screen.getByText("Google Workspace · Gmail asks for your input")
  ).toBeVisible();
  // A field with no description shows its title once, not its short header.
  expect(screen.getByText("Approval choice")).toBeVisible();
  expect(screen.queryByText("Approval ch…")).toBeNull();
  expect(screen.getByText("Send a message").tagName).toBe("STRONG");
  // A URL in a form is not a link, and an image does not load.
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.queryByRole("img")).toBeNull();
  expect(screen.getAllByRole("radio")).toHaveLength(6);
  expect(screen.getByRole("radio", { name: /^Deny/ })).toHaveAttribute(
    "aria-checked",
    "true"
  );
  expect(screen.queryByRole("textbox", { name: /Other answer/ })).toBeNull();

  await user.click(screen.getByRole("radio", { name: /^Allow once/ }));
  await user.click(screen.getByRole("button", { name: "Next" }));
  // A field shows its description under its title.
  expect(screen.getByText("A note for the owner")).toBeVisible();
  const field = screen.getByRole("textbox", { name: "Note" });
  expect(field).toHaveAccessibleDescription("A note for the owner");
  expect(field).toHaveAttribute("maxlength", "20");
  // The field is optional; its text goes as typed as the value, not as a note.
  await user.type(field, " Thanks ");
  await user.click(screen.getByRole("button", { name: "Submit" }));

  await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
  expect(JSON.parse(String(fetchSpy.mock.calls[0]![1]?.body))).toEqual({
    answers: [
      {
        question_id: "approval_choice",
        option_labels: ["Allow once"],
        user_note: null,
      },
      {
        question_id: "note",
        option_labels: [],
        user_note: null,
        value: " Thanks ",
      },
    ],
  });
});

test("a background agent's waiting form names the agent, and its record does not", async () => {
  respond(200, { question_request_id: "form-1", continuation: null });
  const user = setupUser();
  render(<Harness questions={{ ...form, agent_name: "mailer" }} />);

  expect(screen.getByText("mailer wants your answer")).toBeVisible();

  await user.click(screen.getByRole("button", { name: "Decline" }));

  await waitFor(() =>
    expect(screen.queryByText("mailer wants your answer")).toBeNull()
  );
});

test("choosing the chosen option again clears a single-select field only when it is not required", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "form-1",
    continuation,
  });
  const user = setupUser();
  const choiceField = form.questions[0]!;
  render(
    <Harness
      questions={{
        ...form,
        questions: [
          choiceField,
          { ...choiceField, id: "kept", optional: true },
        ],
      }}
    />
  );

  const deny = () => screen.getByRole("radio", { name: /^Deny/ });
  await user.click(deny());
  expect(deny()).toHaveAttribute("aria-checked", "true");
  await user.click(screen.getByRole("button", { name: "Next" }));
  await user.click(deny());
  expect(deny()).toHaveAttribute("aria-checked", "false");
  await user.click(screen.getByRole("button", { name: "Submit" }));

  await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
  expect(JSON.parse(String(fetchSpy.mock.calls[0]![1]?.body))).toEqual({
    answers: [
      {
        question_id: "approval_choice",
        option_labels: ["Deny"],
        user_note: null,
      },
      { question_id: "kept", option_labels: [], user_note: null },
    ],
  });
});

test("Decline declines the form and the record says so", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "form-1",
    continuation,
  });
  const user = setupUser();
  render(<Harness questions={form} />);

  await user.click(screen.getByRole("button", { name: "Decline" }));

  await waitFor(() =>
    expect(screen.getByRole("status")).toHaveTextContent("Declined")
  );
  expect(JSON.parse(String(fetchSpy.mock.calls[0]![1]?.body))).toEqual({
    decline: true,
  });
});

// Jest runs in America/Los_Angeles, eight hours behind UTC in December.
const meetingForm: ToolQuestionRequest = {
  ...form,
  question_request_id: "form-2",
  questions: [
    {
      id: "start",
      header: "Start",
      question: "Start",
      options: [],
      multi_select: false,
      input: { type: "string", format: "date-time" },
      defaults: ["2026-12-10T22:30:45Z"],
    },
  ],
};

test("a date-time field shows its default in local time and sends a timestamp with a time zone", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "form-2",
    continuation,
  });
  const user = setupUser();
  render(<Harness questions={meetingForm} />);

  const field = screen.getByLabelText("Start", { selector: "input" });
  expect(field).toHaveValue("2026-12-10T14:30");
  fireEvent.change(field, { target: { value: "2026-12-11T09:05" } });
  await user.click(screen.getByRole("button", { name: "Submit" }));

  await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
  expect(JSON.parse(String(fetchSpy.mock.calls[0]![1]?.body))).toEqual({
    answers: [
      {
        question_id: "start",
        option_labels: [],
        user_note: null,
        value: "2026-12-11T17:05:00.000Z",
      },
    ],
  });
});

test("an unchanged date-time default goes back as the server sent it", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "form-2",
    continuation,
  });
  const user = setupUser();
  render(<Harness questions={meetingForm} />);

  await user.click(screen.getByRole("button", { name: "Submit" }));

  await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
  expect(JSON.parse(String(fetchSpy.mock.calls[0]![1]?.body))).toEqual({
    answers: [
      {
        question_id: "start",
        option_labels: [],
        user_note: null,
        value: "2026-12-10T22:30:45Z",
      },
    ],
  });
});

test("a date-time default that is not a time leaves the field empty and unanswered", () => {
  render(
    <Harness
      questions={{
        ...meetingForm,
        questions: [{ ...meetingForm.questions[0]!, defaults: ["next week"] }],
      }}
    />
  );

  expect(screen.getByLabelText("Start", { selector: "input" })).toHaveValue("");
  expect(screen.getByRole("button", { name: "Submit" })).toBeDisabled();
});

test("the record of a date-time field shows its value in local time", async () => {
  const user = setupUser();
  render(
    <ToolQuestionCard
      question={{
        turnIndex: 1,
        request: meetingForm,
        status: {
          kind: "answered",
          answers: [
            {
              question_id: "start",
              option_labels: [],
              user_note: null,
              value: "2026-12-10T22:30:45Z",
            },
          ],
          message: null,
        },
      }}
    />
  );

  await user.click(
    screen.getByRole("button", { name: "Expand Answered 1 question" })
  );
  expect(screen.getByText("2026-12-10 14:30")).toBeVisible();
});

test("the record of a form shows and counts the text of its fields", async () => {
  const user = setupUser();
  render(
    <ToolQuestionCard
      question={{
        turnIndex: 1,
        request: { ...form, questions: [form.questions[1]!] },
        status: {
          kind: "answered",
          answers: [
            {
              question_id: "note",
              option_labels: [],
              user_note: null,
              value: "Thanks",
            },
          ],
          message: null,
        },
      }}
    />
  );

  expect(screen.getByRole("status")).toHaveTextContent("Answered 1 question");
  await user.click(
    screen.getByRole("button", { name: "Expand Answered 1 question" })
  );
  expect(screen.getByText("Thanks")).toBeVisible();
});

test("a required field is marked required", async () => {
  const user = setupUser();
  render(
    <Harness
      questions={{
        ...form,
        question_request_id: "form-3",
        questions: [
          { ...form.questions[1]!, optional: false },
          form.questions[1]!,
        ],
      }}
    />
  );

  expect(screen.getByRole("textbox", { name: "Note" })).toBeRequired();
  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(screen.getByRole("textbox", { name: "Note" })).not.toBeRequired();
});
