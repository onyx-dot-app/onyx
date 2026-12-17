import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  keepUnsavedChrome,
  unsavedChrome,
  useUnsavedChrome,
} from "@/lib/chat/browser/chromeChoice";
import { followChatStream } from "@/lib/chat/settleChatSession";
import { useChromeBrowserState } from "@/lib/chat/browser/hooks";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import type { ToolQuestionRequest } from "@/app/app/services/streamingModels";
import ToolBrowserSwitchCard from "@/lib/timeline/chat/message/messageComponents/ToolBrowserSwitchCard";

jest.mock("@/lib/chat/settleChatSession", () => ({
  ...jest.requireActual("@/lib/chat/settleChatSession"),
  followChatStream: jest.fn(),
}));
jest.mock("@/lib/chat/sessionReadiness", () => ({
  fetchSettledChatSession: jest.fn(),
  readChatSessionStatus: jest.fn(),
  waitForChatResponseEnd: jest.fn(),
}));

const REASON = "The page needs your signed-in session.";
const ANSWER_URL = "/question-requests/switch-1/";
const CHROME_STATE_URL = "/api/chat/sessions/session/browser/chrome";

let fetchSpy: jest.SpyInstance;
let answerResponse: () => Response;

beforeEach(() => {
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    questionDrafts: new Map(),
    submittingQuestions: new Set(),
    questionErrors: new Map(),
    nudge: null,
  });
  useUnsavedChrome.setState({ choices: {} });
  useChatSessionStore.setState({
    sessions: new Map(),
    currentSessionId: "session",
  });
  jest.mocked(followChatStream).mockReset();
  answerResponse = () =>
    new Response(
      JSON.stringify({
        question_request_id: "switch-1",
        answered_question_request_ids: ["switch-1"],
        continuation: null,
      }),
      { status: 200 }
    );
  fetchSpy = jest
    .spyOn(global, "fetch")
    .mockImplementation(async (url: RequestInfo | URL) =>
      String(url).includes(ANSWER_URL)
        ? answerResponse()
        : new Response(JSON.stringify({ installations: [], grant: null }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
    );
});
afterEach(() => jest.restoreAllMocks());

function ChromeStateReader() {
  useChromeBrowserState("session", false);
  return null;
}

function renderCard(
  target: "chrome" | "sandbox" = "chrome",
  requester?: string
) {
  const request: ToolQuestionRequest = {
    type: "tool_question_request",
    question_request_id: "switch-1",
    tool_call_id: "call-1",
    agent_name: null,
    questions: [
      {
        id: "browser_switch",
        header: "Browser",
        question: REASON,
        options: [
          { label: "Switch", description: "" },
          { label: "Not now", description: "" },
        ],
        multi_select: false,
        browser_switch: target,
      },
    ],
  };
  return render(
    <>
      <ChromeStateReader />
      <ToolBrowserSwitchCard
        request={request}
        target={target}
        requester={requester}
      />
    </>
  );
}

/** The card's visible text: the live region also announces its title. */
const SHOWN = { ignore: '[role="status"] *, script, style' };

function sentAnswers(): { questionId: string; labels: string[] }[] {
  return fetchSpy.mock.calls
    .filter(([url]) => String(url).includes(ANSWER_URL))
    .flatMap(([, init]) =>
      JSON.parse(String((init as RequestInit).body)).answers.map(
        (item: { question_id: string; option_labels: string[] }) => ({
          questionId: item.question_id,
          labels: item.option_labels,
        })
      )
    );
}

/** Waits for the reader's first read, so later reads are the card's. */
async function firstReadDone(): Promise<number> {
  await waitFor(() => expect(chromeStateReads()).toBeGreaterThan(0));
  return chromeStateReads();
}

function chromeStateReads(): number {
  return fetchSpy.mock.calls.filter(([url]) =>
    String(url).includes(CHROME_STATE_URL)
  ).length;
}

test("an offer of Chrome names the requester, the reason and what changes", () => {
  renderCard("chrome", "Researcher");

  expect(
    screen.getByText("Researcher wants to use your Chrome", SHOWN)
  ).toBeVisible();
  expect(screen.getByText(REASON)).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Switch and continue" })
  ).toBeVisible();
  expect(screen.getByRole("button", { name: "Not now" })).toBeVisible();
});

test("an offer of the sandbox browser shows its own title", () => {
  renderCard("sandbox");

  expect(
    screen.getByText("Onyx wants to use the sandbox browser", SHOWN)
  ).toBeVisible();
});

test("Switch answers the browser_switch question and reads the chat's Chrome state again", async () => {
  const user = setupUser();
  renderCard("chrome");
  const before = await firstReadDone();

  await user.click(screen.getByRole("button", { name: "Switch and continue" }));

  await waitFor(() =>
    expect(sentAnswers()).toEqual([
      { questionId: "browser_switch", labels: ["Switch"] },
    ])
  );
  await waitFor(() => expect(chromeStateReads()).toBeGreaterThan(before));
  expect(useToolRequestUi.getState().localAnswers.get("switch-1")?.kind).toBe(
    "answered"
  );
});

test("Switch drops a saved choice for the other browser and keeps one for the same", async () => {
  const user = setupUser();
  keepUnsavedChrome("session", "sandbox");
  const { unmount } = renderCard("chrome");

  await user.click(screen.getByRole("button", { name: "Switch and continue" }));
  await waitFor(() => expect(sentAnswers()).toHaveLength(1));
  expect(unsavedChrome("session")).toBeNull();
  unmount();

  fetchSpy.mockClear();
  keepUnsavedChrome("session", "chrome");
  renderCard("chrome");
  await user.click(screen.getByRole("button", { name: "Switch and continue" }));
  await waitFor(() => expect(sentAnswers()).toHaveLength(1));
  expect(unsavedChrome("session")).toBe("chrome");
});

test("Not now answers without reading the Chrome state or touching a saved choice", async () => {
  const user = setupUser();
  keepUnsavedChrome("session", "sandbox");
  renderCard("chrome");
  const before = await firstReadDone();

  await user.click(screen.getByRole("button", { name: "Not now" }));

  await waitFor(() =>
    expect(sentAnswers()).toEqual([
      { questionId: "browser_switch", labels: ["Not now"] },
    ])
  );
  expect(chromeStateReads()).toBe(before);
  expect(unsavedChrome("session")).toBe("sandbox");
});

test("a failed answer shows the error, keeps the saved choice and lets the user try again", async () => {
  const user = setupUser();
  keepUnsavedChrome("session", "chrome");
  answerResponse = () =>
    new Response(JSON.stringify({ detail: "Chrome is not connected." }), {
      status: 400,
    });
  const logged = jest.spyOn(console, "error").mockImplementation(() => {});
  renderCard("sandbox");
  const before = await firstReadDone();

  await user.click(screen.getByRole("button", { name: "Switch and continue" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Chrome is not connected."
  );
  expect(logged).toHaveBeenCalledWith(
    "Failed to answer the browser switch card:",
    expect.anything()
  );
  expect(chromeStateReads()).toBe(before);
  expect(unsavedChrome("session")).toBe("chrome");
  expect(
    screen.getByRole("button", { name: "Switch and continue" })
  ).toBeEnabled();
  expect(screen.getByRole("button", { name: "Not now" })).toBeEnabled();
});

test("a second click while the answer is in flight sends nothing more", async () => {
  const user = setupUser();
  let release: () => void = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  fetchSpy.mockImplementation(async (url: RequestInfo | URL) => {
    if (!String(url).includes(ANSWER_URL))
      return new Response(JSON.stringify({ installations: [], grant: null }), {
        status: 200,
      });
    await gate;
    return answerResponse();
  });
  renderCard("chrome");

  await user.click(screen.getByRole("button", { name: "Switch and continue" }));
  await user.click(screen.getByRole("button", { name: "Not now" }));
  release();

  await waitFor(() => expect(sentAnswers()).toHaveLength(1));
  expect(sentAnswers()[0]?.labels).toEqual(["Switch"]);
});
