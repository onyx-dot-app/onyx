/**
 * @jest-environment jsdom
 */
import {
  handedOffChatPrompt,
  handOffChatPrompt,
  PROMPT_HANDOFF_KEY_PREFIX,
} from "@/lib/chat/promptHandoff";

beforeEach(() => window.sessionStorage.clear());

it("gives each handoff its own id and keeps only the newest", () => {
  // Both in the same millisecond.
  const now = jest.spyOn(Date, "now").mockReturnValue(1000);
  const first = handOffChatPrompt("Create an automation that A");
  const second = handOffChatPrompt("Create an automation that B");

  expect(first).toBeTruthy();
  expect(second).toBeTruthy();
  expect(second).not.toBe(first);
  expect(handedOffChatPrompt(first)).toBeNull();
  expect(handedOffChatPrompt(second)).toBe("Create an automation that B");
  now.mockRestore();
});

it("works where crypto.randomUUID is missing, as on a plain-HTTP address", () => {
  const randomUUID = crypto.randomUUID;
  Object.defineProperty(crypto, "randomUUID", {
    value: undefined,
    configurable: true,
  });
  try {
    const id = handOffChatPrompt("Create");
    expect(handedOffChatPrompt(id)).toBe("Create");
  } finally {
    Object.defineProperty(crypto, "randomUUID", {
      value: randomUUID,
      configurable: true,
    });
  }
});

it("keeps the handed-off prompt under the prefix that logout clears", () => {
  handOffChatPrompt("private prompt");

  const keys = Object.keys(window.sessionStorage);
  expect(keys.length).toBeGreaterThan(0);
  expect(keys.every((key) => key.startsWith(PROMPT_HANDOFF_KEY_PREFIX))).toBe(
    true
  );
});

it("gives no id and keeps nothing when the storage refuses the prompt", () => {
  handOffChatPrompt("an older prompt");
  const setItem = jest
    .spyOn(Storage.prototype, "setItem")
    .mockImplementation(() => {
      throw new Error("blocked");
    });
  try {
    expect(handOffChatPrompt("private prompt")).toBeNull();
  } finally {
    setItem.mockRestore();
  }
  expect(Object.keys(window.sessionStorage)).toEqual([]);
});

it("has no prompt without an id", () => {
  expect(handedOffChatPrompt(null)).toBeNull();
});
