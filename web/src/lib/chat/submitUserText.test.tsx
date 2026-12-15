import { renderHook } from "@testing-library/react";
import type { ChatState } from "@/app/app/types";
import type { ChatSessionQueue } from "@/lib/chat/types";
import { useSubmitUserText } from "@/lib/chat/submitUserText";

let waitingQuestionIds: string[] = [];
const answerWithMessage = jest.fn(async () => true);
jest.mock("@/lib/chat/hooks", () => ({
  useWaitingQuestionIds: () => waitingQuestionIds,
  useAnswerWithMessage: () => answerWithMessage,
}));

const llmManager = {
  currentLlm: { name: "openai", provider: "openai", modelName: "gpt" },
  hasTemperatureOverride: false,
  temperature: 0.5,
} as Parameters<typeof useSubmitUserText>[0]["llmManager"];

function queue(overrides: Partial<ChatSessionQueue> = {}): ChatSessionQueue {
  return {
    enabled: true,
    messages: [],
    error: null,
    busy: false,
    needsResponseSelection: false,
    submit: jest.fn(async () => true),
    withdraw: jest.fn(),
    interrupt: jest.fn(),
    ...overrides,
  };
}

function userText(
  chatState: ChatState,
  chatQueue = queue(),
  isMultiModelActive = false
) {
  return renderHook(() =>
    useSubmitUserText({
      chatState,
      queue: chatQueue,
      isMultiModelActive,
      llmManager,
    })
  ).result.current;
}

const text = { message: "Next step", mentions: [] };

beforeEach(() => {
  waitingQuestionIds = [];
  answerWithMessage.mockClear();
});

test("an idle chat sends the text as a new message", async () => {
  const send = jest.fn(async () => true);
  const entry = userText("input");
  expect(entry.route(false)).toBe("send");
  expect(entry.route(true)).toBe("send");
  await expect(entry.submit(text, { send })).resolves.toBe(true);
  expect(send).toHaveBeenCalledWith(text);
});

test("a running response queues text without files with the composer's model", async () => {
  const chatQueue = queue();
  const entry = userText("streaming", chatQueue);
  expect(entry.route(false)).toBe("queue");
  expect(entry.route(true)).toBeNull();
  await entry.submit(text, { delivery: "interrupt" });
  expect(chatQueue.submit).toHaveBeenCalledWith(text, "interrupt", {
    llmOverride: {
      model_provider: "openai",
      model_version: "gpt",
      model_configuration_id: null,
      temperature: undefined,
    },
  });
});

test("a waiting question takes the text as its answer", async () => {
  waitingQuestionIds = ["question-1"];
  const send = jest.fn(async () => true);
  const entry = userText("streaming");
  expect(entry.route(false)).toBe("answer");
  expect(entry.route(true)).toBeNull();
  await expect(entry.submit(text, { send })).resolves.toBe(true);
  expect(answerWithMessage).toHaveBeenCalledWith(["question-1"], "Next step");
  expect(send).not.toHaveBeenCalled();
});

test.each([
  ["a disabled queue", queue({ enabled: false }), false],
  ["a busy queue", queue({ busy: true }), false],
  ["a response to choose", queue({ needsResponseSelection: true }), false],
  ["several models", queue(), true],
])("nothing takes text during a response with %s", async (_, q, multi) => {
  const entry = userText("streaming", q, multi);
  expect(entry.route(false)).toBeNull();
  await expect(entry.submit(text, {})).resolves.toBe(false);
  expect(q.submit).not.toHaveBeenCalled();
});
