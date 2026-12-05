import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { requestBody } from "@tests/setup/integrationTestUtils";
import ToolQuestionCard from "@/lib/timeline/chat/message/messageComponents/ToolQuestionCard";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import { PENDING_QUESTION } from "@/lib/chat/toolQuestions";
import {
  PacketType,
  type ElicitationSchema,
  type ToolQuestion,
  type ToolQuestionRequest,
} from "@/app/app/services/streamingModels";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { followChatStream } from "@/lib/chat/settleChatSession";

jest.mock("@/lib/chat/settleChatSession", () => ({
  ...jest.requireActual("@/lib/chat/settleChatSession"),
  followChatStream: jest.fn(),
}));
jest.mock("@/lib/chat/sessionReadiness", () => ({
  fetchSettledChatSession: jest.fn(),
  readChatSessionStatus: jest.fn(),
  waitForChatResponseEnd: jest.fn(),
}));

const REQUEST_ID = "elicit-1";
const ANSWERS_URL = `/api/chat/question-requests/${REQUEST_ID}/answers`;
const OPTIONS = ["Accept", "Decline", "Cancel"].map((label) => ({
  label,
  description: label,
}));

function formQuestion(id: string, schema: ElicitationSchema): ToolQuestion {
  return {
    id,
    header: "Form",
    question: "Fill in the form.",
    options: OPTIONS,
    multi_select: false,
    elicitation: {
      integration_id: 1,
      server_name: "Booking",
      key: id,
      request: {
        mode: "form",
        message: "Fill in the form.",
        requested_schema: schema,
        field_order: Object.keys(schema.properties),
      },
    },
  };
}

function linkQuestion(id: string, url: string): ToolQuestion {
  return {
    id,
    header: "Link",
    question: `Open ${url}`,
    options: OPTIONS,
    multi_select: false,
    elicitation: {
      integration_id: 1,
      server_name: "Billing",
      key: id,
      request: { mode: "url", message: `Open ${id}.`, url },
    },
  };
}

function renderCard(questions: ToolQuestion[]) {
  const request: ToolQuestionRequest = {
    type: PacketType.TOOL_QUESTION_REQUEST,
    question_request_id: REQUEST_ID,
    tool_call_id: "call-1",
    questions,
  };
  render(
    <ToolQuestionCard
      question={{ turnIndex: 1, request, status: PENDING_QUESTION }}
    />
  );
}

function answered() {
  return jest.spyOn(global, "fetch").mockImplementation(
    async () =>
      new Response(
        JSON.stringify({
          question_request_id: REQUEST_ID,
          continuation: { stream_id: 900, response_ids: [82] },
        }),
        { status: 200 }
      )
  );
}

/** A popup window that the browser opened, or null for a blocked one. */
function popups(...opened: boolean[]) {
  const windows = opened.map((open) =>
    open ? { opener: {}, location: { href: "" } } : null
  );
  const spy = jest.spyOn(window, "open");
  for (const popup of windows)
    spy.mockReturnValueOnce(popup as unknown as Window | null);
  return { spy, windows };
}

function posted(fetchSpy: jest.SpyInstance): unknown {
  return requestBody(fetchSpy, "POST", ANSWERS_URL);
}

function field(name: string) {
  return screen.getByRole("textbox", { name: new RegExp(`^${name}( |$)`) });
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
});
afterEach(() => jest.restoreAllMocks());

test("a number out of range shows an error and keeps the user's number", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("booking", {
      type: "object",
      properties: { size: { type: "integer", minimum: 1, maximum: 12 } },
      required: ["size"],
    }),
  ]);
  await user.type(field("size"), "20");
  await user.tab();
  expect(field("size")).toHaveValue("20");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  expect(screen.getByText("Enter 12 or less.")).toBeInTheDocument();
  expect(fetchSpy).not.toHaveBeenCalled();
});

test("negatives and long decimals pass when the schema allows them", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("reading", {
      type: "object",
      properties: {
        offset: { type: "number" },
        count: { type: "integer" },
      },
      required: ["offset", "count"],
    }),
  ]);
  await user.type(field("offset"), "-0.123456789");
  await user.type(field("count"), "2.5");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  // An integer still needs a whole number.
  expect(screen.getByText("Enter a whole number.")).toBeInTheDocument();
  expect(fetchSpy).not.toHaveBeenCalled();

  await user.clear(field("count"));
  await user.type(field("count"), "-3");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(posted(fetchSpy)).toEqual({
    answers: [
      {
        question_id: "reading",
        option_labels: ["Accept"],
        user_note: null,
        content: { offset: -0.123456789, count: -3 },
      },
    ],
  });
});

test("an empty text in a required field is a value", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("profile", {
      type: "object",
      properties: { nickname: { type: "string" } },
      required: ["nickname"],
    }),
  ]);
  await user.type(field("nickname"), "a");
  await user.clear(field("nickname"));
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(posted(fetchSpy)).toEqual({
    answers: [
      {
        question_id: "profile",
        option_labels: ["Accept"],
        user_note: null,
        content: { nickname: "" },
      },
    ],
  });
});

test("an optional switch that the user did not touch is not sent", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("terms", {
      type: "object",
      properties: { name: { type: "string" }, newsletter: { type: "boolean" } },
      required: ["name"],
    }),
  ]);
  await user.type(field("name"), "Ada");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(posted(fetchSpy)).toEqual({
    answers: [
      {
        question_id: "terms",
        option_labels: ["Accept"],
        user_note: null,
        content: { name: "Ada" },
      },
    ],
  });
});

test("a length counts code points, as JSON Schema does", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("mood", {
      type: "object",
      properties: { emoji: { type: "string", maxLength: 2 } },
      required: ["emoji"],
    }),
  ]);
  // Two code points, four UTF-16 units.
  await user.type(field("emoji"), "😀😀");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(posted(fetchSpy)).toEqual({
    answers: [
      {
        question_id: "mood",
        option_labels: ["Accept"],
        user_note: null,
        content: { emoji: "😀😀" },
      },
    ],
  });
});

test("each link opens on its own click, and Accept waits for every link", async () => {
  const fetchSpy = answered();
  const { spy, windows } = popups(true, false, true);
  const user = setupUser();
  renderCard([
    linkQuestion("first", "https://one.example.com/a"),
    linkQuestion("second", "https://two.example.com/b"),
  ]);
  await user.click(
    screen.getByRole("button", { name: "Open one.example.com" })
  );
  expect(windows[0]?.location.href).toBe("https://one.example.com/a");
  expect(fetchSpy).not.toHaveBeenCalled();

  // A blocked popup is not an opened link.
  await user.click(
    screen.getByRole("button", { name: "Open two.example.com" })
  );
  expect(
    screen.getByText(/Your browser blocked the link/, { exact: false })
  ).toBeInTheDocument();
  expect(fetchSpy).not.toHaveBeenCalled();

  await user.click(
    screen.getByRole("button", { name: "Open two.example.com" })
  );
  expect(spy).toHaveBeenCalledTimes(3);
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(posted(fetchSpy)).toEqual({
    answers: ["first", "second"].map((id) => ({
      question_id: id,
      option_labels: ["Accept"],
      user_note: null,
      content: null,
    })),
  });
});

test("a required switch sends false without a touch", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("terms", {
      type: "object",
      properties: { agree: { type: "boolean" } },
      required: ["agree"],
    }),
  ]);
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(posted(fetchSpy)).toEqual({
    answers: [
      {
        question_id: "terms",
        option_labels: ["Accept"],
        user_note: null,
        content: { agree: false },
      },
    ],
  });
});

test("a link accept that failed can be sent again", async () => {
  const consoleError = jest
    .spyOn(console, "error")
    .mockImplementation(() => {});
  const fetchSpy = jest
    .spyOn(global, "fetch")
    .mockResolvedValueOnce(new Response("{}", { status: 500 }))
    .mockResolvedValue(
      new Response(
        JSON.stringify({
          question_request_id: REQUEST_ID,
          continuation: { stream_id: 900, response_ids: [82] },
        }),
        { status: 200 }
      )
    );
  popups(true);
  const user = setupUser();
  renderCard([linkQuestion("only", "https://one.example.com/a")]);
  await user.click(
    screen.getByRole("button", { name: "Open one.example.com" })
  );
  await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1));
  await user.click(await screen.findByRole("button", { name: "Submit" }));
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(fetchSpy).toHaveBeenCalledTimes(2);
  expect(consoleError).toHaveBeenCalledWith(
    "Failed to answer the server's request:",
    expect.any(Error)
  );
  consoleError.mockRestore();
});

test("the card names the server and links to its integration page", () => {
  renderCard([linkQuestion("pay", "https://billing.example.com/pay")]);
  expect(screen.getByRole("link", { name: "Open Billing" })).toHaveAttribute(
    "href",
    "/app/customize/integrations/1"
  );
});

test.each(["tomorrow", "2026-02-30", "2026-1-5"])(
  "a date field refuses %s before it sends anything",
  async (value) => {
    const fetchSpy = answered();
    const user = setupUser();
    renderCard([
      formQuestion("booking", {
        type: "object",
        properties: { day: { type: "string", format: "date" } },
        required: ["day"],
      }),
    ]);
    await user.type(field("day"), value);
    await user.click(screen.getByRole("button", { name: "Submit" }));
    expect(
      screen.getByText("Enter a real date as YYYY-MM-DD.")
    ).toBeInTheDocument();
    expect(fetchSpy).not.toHaveBeenCalled();
  }
);

test("a real date is sent", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("booking", {
      type: "object",
      properties: { day: { type: "string", format: "date" } },
      required: ["day"],
    }),
  ]);
  await user.type(field("day"), "2028-02-29");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
  expect(posted(fetchSpy)).toMatchObject({
    answers: [{ content: { day: "2028-02-29" } }],
  });
});

test("an integer too large for JSON numbers is refused", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("booking", {
      type: "object",
      properties: { count: { type: "integer" } },
      required: ["count"],
    }),
  ]);
  await user.type(field("count"), "9007199254740993");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  expect(screen.getByText("Enter a whole number.")).toBeInTheDocument();
  expect(fetchSpy).not.toHaveBeenCalled();
});

test("an empty-string choice can be picked and sent", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("booking", {
      type: "object",
      properties: {
        note: {
          type: "string",
          oneOf: [
            { const: "", title: "No note" },
            { const: "vip", title: "VIP" },
          ],
        },
      },
      required: ["note"],
    }),
  ]);
  await user.click(screen.getByRole("combobox", { name: "note" }));
  await user.click(screen.getByRole("option", { name: "No note" }));
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
  expect(posted(fetchSpy)).toMatchObject({
    answers: [{ content: { note: "" } }],
  });
});

test("a field named like an inherited property needs its own value", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("profile", {
      type: "object",
      properties: { constructor: { type: "string" as const } },
      required: ["constructor"],
    }),
  ]);
  await user.click(screen.getByRole("button", { name: "Submit" }));
  expect(fetchSpy).not.toHaveBeenCalled();
  await user.type(field("constructor"), "x");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(posted(fetchSpy)).toEqual({
    answers: [
      {
        question_id: "profile",
        option_labels: ["Accept"],
        user_note: null,
        content: { constructor: "x" },
      },
    ],
  });
});

test("the record shows a sent number in the locale's format", async () => {
  const user = setupUser();
  const request: ToolQuestionRequest = {
    type: PacketType.TOOL_QUESTION_REQUEST,
    question_request_id: REQUEST_ID,
    tool_call_id: "call-1",
    questions: [
      formQuestion("booking", {
        type: "object",
        properties: { budget: { type: "number" }, offset: { type: "number" } },
      }),
    ],
  };
  render(
    <ToolQuestionCard
      question={{
        turnIndex: 1,
        request,
        status: {
          kind: "answered",
          answers: [
            {
              question_id: "booking",
              option_labels: ["Accept"],
              content: { budget: 1234.5, offset: -0.123456789 },
            },
          ],
          message: null,
        },
      }}
    />
  );
  await user.click(
    screen.getByRole("button", { name: /Sent the form to Booking/ })
  );
  expect(screen.getByText("budget: 1,234.5")).toBeInTheDocument();
  expect(screen.getByText("offset: -0.123456789")).toBeInTheDocument();
});

test("a limit shows in the locale's format", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("booking", {
      type: "object",
      properties: { budget: { type: "number", maximum: 1234.5 } },
      required: ["budget"],
    }),
  ]);
  await user.type(field("budget"), "2000");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  expect(screen.getByText("Enter 1,234.5 or less.")).toBeInTheDocument();
  expect(fetchSpy).not.toHaveBeenCalled();
});

test("a required multi-select with no choice sends an empty list", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("booking", {
      type: "object",
      properties: {
        extras: { type: "array", items: { enum: ["a", "b"] } },
      },
      required: ["extras"],
    }),
  ]);
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(posted(fetchSpy)).toMatchObject({
    answers: [{ content: { extras: [] } }],
  });
});

test("the record names the request of each value", async () => {
  const user = setupUser();
  const dateForm = (id: string, message: string): ToolQuestion => {
    const question = formQuestion(id, {
      type: "object",
      properties: { date: { type: "string" } },
    });
    const elicitation = question.elicitation!;
    return {
      ...question,
      question: message,
      elicitation: {
        ...elicitation,
        request: { ...elicitation.request, message },
      },
    };
  };
  const request: ToolQuestionRequest = {
    type: PacketType.TOOL_QUESTION_REQUEST,
    question_request_id: REQUEST_ID,
    tool_call_id: "call-1",
    questions: [dateForm("out", "Departure"), dateForm("back", "Return")],
  };
  render(
    <ToolQuestionCard
      question={{
        turnIndex: 1,
        request,
        status: {
          kind: "answered",
          answers: ["out", "back"].map((id, index) => ({
            question_id: id,
            option_labels: ["Accept"],
            content: { date: `2026-12-0${index + 1}` },
          })),
          message: null,
        },
      }}
    />
  );
  await user.click(
    screen.getByRole("button", { name: /Sent the form to Booking/ })
  );
  const departure = screen.getByText("Departure").parentElement!;
  const back = screen.getByText("Return").parentElement!;
  expect(departure).toHaveTextContent("date: 2026-12-01");
  expect(departure).not.toHaveTextContent("2026-12-02");
  expect(back).toHaveTextContent("date: 2026-12-02");
});

test("a multi-select default outside the choices is dropped", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("contact", {
      type: "object",
      properties: {
        channels: {
          type: "array",
          items: { enum: ["email", "sms"] },
          default: ["email", "legacy"],
        },
      },
      required: ["channels"],
    }),
  ]);
  await user.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(posted(fetchSpy)).toMatchObject({
    answers: [{ content: { channels: [] } }],
  });
});

test("an integer field refuses a decimal that rounds to a whole number", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  renderCard([
    formQuestion("booking", {
      type: "object",
      properties: { count: { type: "integer" } },
      required: ["count"],
    }),
  ]);
  await user.type(field("count"), "1.0000000000000001");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  expect(screen.getByText("Enter a whole number.")).toBeInTheDocument();
  expect(fetchSpy).not.toHaveBeenCalled();
});

test("an edit clears the error of a failed submit", async () => {
  jest.spyOn(console, "error").mockImplementation(() => {});
  jest.spyOn(global, "fetch").mockResolvedValue(
    new Response(JSON.stringify({ detail: "Invalid email" }), {
      status: 400,
    })
  );
  const user = setupUser();
  renderCard([
    formQuestion("profile", {
      type: "object",
      properties: { email: { type: "string" } },
      required: ["email"],
    }),
  ]);
  await user.type(field("email"), "ada");
  await user.click(screen.getByRole("button", { name: "Submit" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email");
  await user.type(field("email"), "@example.com");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("the record shows each request's action when the actions differ", async () => {
  const user = setupUser();
  const dateForm = (id: string, message: string): ToolQuestion => {
    const question = formQuestion(id, {
      type: "object",
      properties: { date: { type: "string" } },
    });
    const elicitation = question.elicitation!;
    return {
      ...question,
      question: message,
      elicitation: {
        ...elicitation,
        request: { ...elicitation.request, message },
      },
    };
  };
  const request: ToolQuestionRequest = {
    type: PacketType.TOOL_QUESTION_REQUEST,
    question_request_id: REQUEST_ID,
    tool_call_id: "call-1",
    questions: [dateForm("out", "Departure"), dateForm("back", "Return")],
  };
  render(
    <ToolQuestionCard
      question={{
        turnIndex: 1,
        request,
        status: {
          kind: "answered",
          answers: [
            { question_id: "out", option_labels: ["Decline"], content: null },
            {
              question_id: "back",
              option_labels: ["Accept"],
              content: { date: "2026-12-02" },
            },
          ],
          message: null,
        },
      }}
    />
  );
  await user.click(
    screen.getByRole("button", { name: /Answered the requests of Booking/ })
  );
  const departure = screen.getByText("Departure").parentElement!;
  const back = screen.getByText("Return").parentElement!;
  expect(departure).toHaveTextContent("Action: Decline");
  expect(back).toHaveTextContent("Action: Submit");
  expect(back).toHaveTextContent("date: 2026-12-02");
});
