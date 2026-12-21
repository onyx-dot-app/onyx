import {
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import ToolQuestionCard from "@/lib/timeline/chat/message/messageComponents/ToolQuestionCard";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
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

/** A waiting card as the requests dock renders it. */
function Harness({ questions = request }: { questions?: ToolQuestionRequest }) {
  return <ToolQuestionCard request={questions} />;
}

/** Text queries that skip the card's screen-reader announcement, which
 * repeats the title. */
const SHOWN = { ignore: '[role="status"] *, script, style' };

/** What this client recorded for the question after its answer. */
function localAnswer(questionRequestId: string) {
  return useToolRequestUi.getState().localAnswers.get(questionRequestId);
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
    questionDrafts: new Map(),
    submittingQuestions: new Set(),
    questionErrors: new Map(),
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

test("the card's title is the question it shows, with no requester line", async () => {
  const user = setupUser();
  render(<Harness questions={threeQuestions} />);

  expect(screen.getByText("Which files should I change?", SHOWN)).toBeVisible();
  expect(screen.queryByText(/wants to/)).toBeNull();

  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(screen.getByText("How should the notes look?", SHOWN)).toBeVisible();
  expect(screen.queryByText("Which files should I change?")).toBeNull();
  expect(screen.getAllByText("How should the notes look?", SHOWN)).toHaveLength(
    1
  );
});

test("the Other note is one of the choices and the answer follows the continuation", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "question-1",
    answered_question_request_ids: ["question-1"],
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
  expect(localAnswer("question-1")).toEqual({
    kind: "answered",
    answers: [
      {
        question_id: "scope",
        option_labels: [],
        user_note: "Docs and the README",
      },
    ],
    message: null,
  });
});

test("a multi-select question takes several options and a note", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "question-3",
    answered_question_request_ids: ["question-3"],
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
  expect(localAnswer("question-3")?.kind).toBe("answered");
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
    answered_question_request_ids: ["question-4"],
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
    latest_response_status: "complete",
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
    expect(localAnswer("question-1")).toEqual({ kind: "closed" })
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
  // The header's fold button comes first.
  await user.tab();
  expect(screen.getByRole("button", { name: /^Fold / })).toHaveFocus();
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
  expect(first).toHaveAttribute("aria-checked", "true");
  // Enter on the chosen option clears it, as a click does; the question
  // needs an answer, so Submit turns off until Enter chooses it again.
  await user.keyboard("{Enter}");
  expect(first).toHaveAttribute("aria-checked", "false");
  expect(screen.getByRole("button", { name: "Submit" })).toBeDisabled();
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
    answered_question_request_ids: ["question-2"],
    continuation,
  });
  const user = setupUser();
  render(<Harness questions={threeQuestions} />);
  const back = screen.getByRole("button", { name: "Back" });

  expect(screen.getByText("Question 1 of 3")).toBeInTheDocument();
  expect(
    screen.getByText("Which files should I change?", SHOWN)
  ).toBeInTheDocument();
  expect(screen.queryByText("How should the notes look?")).toBeNull();
  expect(back).toBeDisabled();
  await user.click(screen.getByRole("radio", { name: /^Docs/ }));

  // Next moves on without an answer; it does not submit.
  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(screen.getByText("Question 2 of 3")).toBeInTheDocument();
  expect(
    screen.getByText("How should the notes look?", SHOWN)
  ).toBeInTheDocument();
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
  expect(localAnswer("question-2")?.kind).toBe("answered");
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
    answered_question_request_ids: ["form-1"],
    continuation,
  });
  const user = setupUser();
  render(<Harness questions={form} />);

  expect(
    screen.getByText("Google Workspace · Gmail asks for your input")
  ).toBeVisible();
  // A field with no description shows its title once, not its short header.
  expect(screen.getByText("Approval choice", SHOWN)).toBeVisible();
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

test("a background agent's waiting form names the agent", () => {
  render(<Harness questions={{ ...form, agent_name: "mailer" }} />);

  expect(screen.getByText("mailer wants your answer")).toBeVisible();
  expect(
    screen.getByText("Google Workspace · Gmail asks for your input")
  ).toBeVisible();
});

test("choosing the chosen option again clears a single-select field, and a required one then blocks Submit", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "form-1",
    answered_question_request_ids: ["form-1"],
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
  const submit = () => screen.getByRole("button", { name: "Submit" });
  expect(deny()).toHaveAttribute("aria-checked", "true");
  await user.click(deny());
  expect(deny()).toHaveAttribute("aria-checked", "false");
  await user.click(screen.getByRole("button", { name: "Next" }));
  await user.click(deny());
  expect(deny()).toHaveAttribute("aria-checked", "false");
  expect(submit()).toBeDisabled();
  expect(screen.getByText("Answer question 1 to submit.")).toBeVisible();

  await user.click(screen.getByRole("button", { name: "Back" }));
  await user.click(deny());
  expect(deny()).toHaveAttribute("aria-checked", "true");
  await user.click(screen.getByRole("button", { name: "Next" }));
  await user.click(submit());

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

test("a key that lands on the chosen option of an optional field keeps it", async () => {
  const user = setupUser();
  const choiceField = form.questions[0]!;
  render(
    <Harness
      questions={{
        ...form,
        questions: [{ ...choiceField, optional: true, defaults: [] }],
      }}
    />
  );
  const [first] = screen.getAllByRole("radio");

  await user.click(first!);
  await user.keyboard("{Home}");
  expect(first).toHaveFocus();
  expect(first).toHaveAttribute("aria-checked", "true");
  await user.keyboard("{End}");
  const last = screen.getByRole("radio", { name: /^Deny/ });
  await user.keyboard("{End}");
  expect(last).toHaveAttribute("aria-checked", "true");
  await user.keyboard("{ArrowDown}{ArrowUp}");
  expect(last).toHaveAttribute("aria-checked", "true");
});

test("Decline declines the form", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "form-1",
    answered_question_request_ids: ["form-1"],
    continuation,
  });
  const user = setupUser();
  render(<Harness questions={form} />);

  await user.click(screen.getByRole("button", { name: "Decline" }));

  await waitFor(() =>
    expect(localAnswer("form-1")).toEqual({ kind: "declined" })
  );
  expect(JSON.parse(String(fetchSpy.mock.calls[0]![1]?.body))).toEqual({
    decline: true,
  });
});

test("a failed send's error stays when the dock swaps the card out and back", async () => {
  respond(500, { detail: "The server is down." });
  jest.spyOn(console, "error").mockImplementation(() => {});
  const user = setupUser();
  const { unmount } = render(<Harness questions={form} />);

  await user.click(screen.getByRole("button", { name: "Decline" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The server is down."
  );

  unmount();
  render(<Harness questions={form} />);
  expect(screen.getByRole("alert")).toHaveTextContent("The server is down.");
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
    answered_question_request_ids: ["form-2"],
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
    answered_question_request_ids: ["form-2"],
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

test("a local time that the clocks skip keeps the field invalid", async () => {
  const fetchSpy = respond(200, {
    question_request_id: "form-2",
    answered_question_request_ids: ["form-2"],
    continuation,
  });
  const user = setupUser();
  render(<Harness questions={meetingForm} />);

  // Los Angeles moves its clocks from 02:00 to 03:00 on 8 March 2026.
  const field = screen.getByLabelText("Start", { selector: "input" });
  fireEvent.change(field, { target: { value: "2026-03-08T02:30" } });

  expect(screen.getByRole("alert")).toHaveTextContent(
    "This time does not exist in your time zone. Enter another time."
  );
  expect(field).toHaveAttribute("aria-invalid", "true");
  expect(screen.getByRole("button", { name: "Submit" })).toBeDisabled();

  fireEvent.change(field, { target: { value: "2026-03-08T03:30" } });
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
  expect(
    JSON.parse(String(fetchSpy.mock.calls[0]![1]?.body)).answers[0].value
  ).toBe("2026-03-08T10:30:00.000Z");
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
