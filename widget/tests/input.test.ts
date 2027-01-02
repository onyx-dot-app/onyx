import { describe, expect, it, mock } from "bun:test";
import { OnyxChatWidget } from "../src/widget";

function pressEnter(init: Partial<KeyboardEvent> = {}) {
  const widget = new OnyxChatWidget();
  const sendMessage = mock(async () => {});
  widget["sendMessage"] = sendMessage;
  const event = {
    key: "Enter",
    shiftKey: false,
    isComposing: false,
    keyCode: 13,
    preventDefault: mock(() => {}),
    stopPropagation: mock(() => {}),
    ...init,
  };
  widget["handleKeyDown"](event as unknown as KeyboardEvent);
  return { event, sendMessage };
}

describe("message input", () => {
  it("sends the message on Enter", () => {
    const { event, sendMessage } = pressEnter();

    expect(sendMessage).toHaveBeenCalledTimes(1);
    expect(event.preventDefault).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["isComposing", { isComposing: true, keyCode: 13 }],
    ["key code 229, as in Safari", { isComposing: false, keyCode: 229 }],
  ])("does not send while an input method converts text: %s", (_, init) => {
    const { event, sendMessage } = pressEnter(init);

    expect(sendMessage).not.toHaveBeenCalled();
    expect(event.preventDefault).not.toHaveBeenCalled();
    // The host page must still not see a key that the widget's input uses.
    expect(event.stopPropagation).toHaveBeenCalledTimes(1);
  });
});
