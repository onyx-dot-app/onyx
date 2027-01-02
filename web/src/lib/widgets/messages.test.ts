import { parseWidgetMessage } from "@/lib/widgets/messages";

const frame = {} as Window;
const SECRET = "frame-secret";

describe("parseWidgetMessage", () => {
  test("refuses a message without the frame's secret", () => {
    const source = { source: frame, origin: "null" };
    // A page that the frame navigated to has the frame's window and origin,
    // but not the secret.
    expect(
      parseWidgetMessage({ ...source, data: { type: "ready" } }, frame, SECRET)
    ).toBeNull();
    expect(
      parseWidgetMessage(
        { ...source, data: { type: "prompt", text: "hi", secret: "guess" } },
        frame,
        SECRET
      )
    ).toBeNull();
  });

  test("refuses a message from another source or origin", () => {
    const data = { type: "ready", secret: SECRET };
    expect(
      parseWidgetMessage(
        { source: {} as Window, origin: "null", data },
        frame,
        SECRET
      )
    ).toBeNull();
    expect(
      parseWidgetMessage({ source: null, origin: "null", data }, frame, SECRET)
    ).toBeNull();
    expect(
      parseWidgetMessage(
        { source: frame, origin: "https://onyx.example.com", data },
        frame,
        SECRET
      )
    ).toBeNull();
    // A frame that is not mounted has no window.
    expect(
      parseWidgetMessage({ source: null, origin: "null", data }, null, SECRET)
    ).toBeNull();
  });
});
