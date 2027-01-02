import { afterEach, beforeEach, expect, jest, test } from "@jest/globals";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { Alert, Platform, Share } from "react-native";
import { toast } from "@/hooks/useToast";
import { openUrl } from "@/chat/openSource";
import { DilCard } from "../DilCard";
import { MermaidCard } from "../MermaidCard";
import { VisualCard } from "../VisualCard";
import { WidgetSendContext } from "../WidgetSendContext";

const mockCopy = jest.fn<(text: string) => Promise<boolean>>();
jest.mock("expo-clipboard", () => ({
  setStringAsync: (text: string) => mockCopy(text),
}));
const mockPost = jest.fn();
let mockMode = "light";
jest.mock("react-native/Libraries/Utilities/useColorScheme", () => ({
  default: () => mockMode,
  __esModule: true,
}));
jest.mock("react-native-webview", () => {
  const React = jest.requireActual<typeof import("react")>("react");
  const { View } =
    jest.requireActual<typeof import("react-native")>("react-native");
  return {
    WebView: React.forwardRef(function MockWebView(props: object, ref) {
      React.useImperativeHandle(ref, () => ({ postMessage: mockPost }));
      return <View {...props} testID="frame" />;
    }),
  };
});
const mockInstance = jest.fn(() => "https://chat.example/team/onyx/");
jest.mock("@/state/session", () => ({
  getStoredServerUrl: () => mockInstance(),
}));
const mockWrite = jest.fn();
jest.mock("expo-file-system", () => ({
  Paths: { cache: "file:///cache" },
  File: class {
    uri: string;
    constructor(directory: string, name: string) {
      this.uri = `${directory}/${name}`;
    }
    create() {}
    write = mockWrite;
  },
}));
jest.mock("expo-crypto", () => ({ randomUUID: jest.fn(() => "test-secret") }));
jest.mock("@/chat/openSource", () => ({ openUrl: jest.fn() }));
jest.mock("@/hooks/useReducedMotion", () => ({
  useReducedMotion: () => false,
}));

beforeEach(() => {
  jest.useFakeTimers();
  mockMode = "light";
});
afterEach(() => {
  toast.clearAll();
  jest.useRealTimers();
  jest.restoreAllMocks();
});
const frame = () => screen.getByTestId("frame");
function message(data: object) {
  fireEvent(frame(), "message", {
    nativeEvent: { data: JSON.stringify({ secret: "test-secret", ...data }) },
  });
}
const card = (
  code = "hello",
  status: "streaming" | "complete" = "complete",
) => (
  <VisualCard
    cacheKey="one"
    title="monthly_sales"
    code={code}
    status={status}
  />
);

test("passes the native array shape for disabled data detectors", () => {
  render(card());
  expect(frame().props.dataDetectorTypes).toEqual(["none"]);
});

test("only the initial blank document can load and only authenticated messages size it", () => {
  render(card());
  const allow = frame().props.onShouldStartLoadWithRequest;
  expect(allow({ url: "https://chat.example" })).toBe(false);
  expect(allow({ url: "about:blank" })).toBe(true);
  expect(allow({ url: "about:blank" })).toBe(false);
  expect(allow({ url: "tel:123" })).toBe(false);
  message({ type: "size", height: 9999, secret: "wrong" });
  expect(frame().props.containerStyle.height).toBe(80);
  message({ type: "size", height: 9999 });
  expect(frame().props.containerStyle.height).toBe(1600);
});
test("one touch allows one send and a rejected send can be retried", async () => {
  const send = jest
    .fn<(text: string) => Promise<"accepted" | "refused">>()
    .mockResolvedValueOnce("refused")
    .mockResolvedValue("accepted");
  render(
    <WidgetSendContext.Provider value={send}>
      {card()}
    </WidgetSendContext.Provider>,
  );
  const prompt = { type: "prompt", text: "Compare" };
  message(prompt);
  expect(send).not.toHaveBeenCalled();
  fireEvent(frame(), "touchEnd");
  await act(async () => {
    message(prompt);
    message(prompt);
  });
  expect(send).toHaveBeenCalledTimes(1);
  await act(async () => {
    fireEvent.press(screen.getByText("Retry"));
  });
  expect(send).toHaveBeenCalledTimes(2);
  expect(screen.queryByText("Retry")).toBeNull();
});
test("links require confirmation after a touch", () => {
  const alert = jest.spyOn(Alert, "alert").mockImplementation(() => {});
  render(card());
  fireEvent(frame(), "touchEnd");
  message({ type: "link", url: "https://example.org/" });
  expect(openUrl).not.toHaveBeenCalled();
  alert.mock.calls[0]?.[2]?.[1]?.onPress?.();
  expect(openUrl).toHaveBeenCalledWith("https://example.org/");
});
test("coalesces live updates, finalizes once and changes theme in place", () => {
  const { rerender } = render(card("<p>a", "streaming"));
  const source = frame().props.source;
  message({ type: "ready" });
  rerender(card("<p>ab", "streaming"));
  rerender(card("<p>abc", "streaming"));
  act(() => jest.advanceTimersByTime(100));
  rerender(card("<p>abc</p>"));
  mockMode = "dark";
  rerender(card("<p>abc</p>"));
  expect(frame().props.source).toBe(source);
  const posts = mockPost.mock.calls.map(([data]) => JSON.parse(String(data)));
  expect(posts.filter((m) => m.final)).toEqual([
    { type: "render", final: true, code: "<p>abc</p>" },
  ]);
  expect(
    posts.filter((m) => m.type === "render" && !m.final).map((m) => m.code),
  ).toEqual(["<p>a", "<p>abc"]);
  expect(posts.at(-1)).toMatchObject({ type: "theme", mode: "dark" });
});
test("replaces a lost process only once", () => {
  render(card());
  const first = frame();
  fireEvent(first, "contentProcessDidTerminate");
  expect(frame()).not.toBe(first);
  fireEvent(frame(), "renderProcessGone");
  expect(screen.getByText(/unavailable/i)).toBeTruthy();
});
test("a stalled load gets one more attempt", () => {
  const { rerender } = render(card("a", "streaming"));
  const first = frame();
  act(() => jest.advanceTimersByTime(3000));
  rerender(card("ab", "streaming"));
  act(() => jest.advanceTimersByTime(2000));
  expect(frame()).not.toBe(first);
  expect(frame()).toBeTruthy();
  act(() => jest.advanceTimersByTime(5000));
  expect(screen.getByText(/unavailable/i)).toBeTruthy();
});

test("diagram errors and the code toggle expose the original source", () => {
  const code = "flowchart LR\nA --> B";
  render(<MermaidCard code={code} cacheKey="diagram" />);
  expect(frame().props.source.html).toContain("/widget-libs/mermaid-frame.js");
  fireEvent.press(screen.getByText("Code"));
  expect(screen.getByText(/flowchart/)).toBeTruthy();
  fireEvent.press(screen.getByText("Diagram"));
  message({ type: "error" });
  expect(screen.getByText(/Could not display/)).toBeTruthy();
  expect(screen.getByText(/flowchart/)).toBeTruthy();
});

test("a card loads the card frame and shows its source when it cannot draw", async () => {
  const code = '<card title="Loan"><metric label="Rate" value={5}/></card>';
  render(<DilCard code={code} cacheKey="card" />);
  expect(frame().props.accessibilityLabel).toBe("Loan");
  const html = frame().props.source.html;
  expect(html).toContain("/widget-libs/dil-frame.js");
  expect(html).toContain("'wasm-unsafe-eval'");
  message({ type: "error" });
  expect(screen.getByText(/Could not display this card/)).toBeTruthy();
  expect(screen.getByText(code)).toBeTruthy();
  mockCopy.mockResolvedValueOnce(true);
  await act(async () => {
    fireEvent.press(screen.getByText("Copy"));
  });
  expect(mockCopy).toHaveBeenCalledWith(code);
});

test("a card that the model still writes shows no frame", () => {
  render(<DilCard code="" cacheKey="card" pending />);
  expect(screen.getByText("Drawing")).toBeTruthy();
  expect(screen.queryByTestId("frame")).toBeNull();
});

test("expanding enables zoom and scrolling only in the viewer", () => {
  render(card());
  fireEvent.press(screen.getByLabelText("Expand"));
  const views = screen.getAllByTestId("frame", { includeHiddenElements: true });
  expect(views.map((v) => v.props.scrollEnabled)).toEqual([false, true]);
  expect(views.map((v) => v.props.setBuiltInZoomControls)).toEqual([
    false,
    true,
  ]);
  fireEvent.press(screen.getByLabelText("Close"));
  expect(frame().props.scrollEnabled).toBe(false);
});

test("a keyboard prompt needs native confirmation and is rate limited", async () => {
  const alert = jest.spyOn(Alert, "alert").mockImplementation(() => {});
  const send = jest
    .fn<() => Promise<"accepted">>()
    .mockResolvedValue("accepted");
  render(
    <WidgetSendContext.Provider value={send}>
      {card()}
    </WidgetSendContext.Provider>,
  );
  const prompt = { type: "prompt", keyboard: true, text: "Compare" };
  message({ ...prompt, secret: "wrong" });
  expect(alert).not.toHaveBeenCalled();
  message(prompt);
  message(prompt);
  expect(alert).toHaveBeenCalledTimes(1);
  expect(send).not.toHaveBeenCalled();
  await act(async () => {
    alert.mock.calls[0]?.[2]?.[1]?.onPress?.();
  });
  expect(send).toHaveBeenCalledWith("Compare");
});
test("an uncertain send does not offer a duplicate", async () => {
  render(
    <WidgetSendContext.Provider value={async () => "uncertain"}>
      {card()}
    </WidgetSendContext.Provider>,
  );
  fireEvent(frame(), "touchEnd");
  await act(async () => {
    message({ type: "prompt", text: "Compare" });
  });
  expect(screen.getByText(/check the chat/i)).toBeTruthy();
  expect(screen.queryByText("Retry")).toBeNull();
});
test("a missing server runtime offers the web fallback with the visual title", () => {
  render(card());
  message({ type: "unavailable" });
  expect(screen.getByText("monthly sales")).toBeTruthy();
  expect(screen.getByText(/Open this chat on the web/)).toBeTruthy();
  expect(screen.queryByTestId("frame")).toBeNull();
  expect(screen.queryByLabelText("Expand")).toBeNull();
});
test("diagram copy reports both clipboard refusal and failure", async () => {
  const error = jest.spyOn(toast, "error");
  const success = jest.spyOn(toast, "success");
  mockCopy
    .mockResolvedValueOnce(false)
    .mockRejectedValueOnce(new Error("denied"))
    .mockResolvedValueOnce(true);
  render(<MermaidCard code="graph LR" cacheKey="diagram" />);
  for (let i = 0; i < 3; i++)
    await act(async () => {
      fireEvent.press(screen.getByText("Copy"));
    });
  expect(error).toHaveBeenCalledTimes(2);
  expect(success).toHaveBeenCalledTimes(1);
});

test("a refused send survives document replacement and closing the full-screen viewer", async () => {
  render(
    <WidgetSendContext.Provider value={async () => "refused"}>
      {card()}
    </WidgetSendContext.Provider>,
  );
  fireEvent(frame(), "touchEnd");
  await act(async () => {
    message({ type: "prompt", text: "Compare" });
  });
  fireEvent(frame(), "contentProcessDidTerminate");
  expect(screen.getByText("Retry")).toBeTruthy();
  fireEvent.press(screen.getByLabelText("Expand"));
  expect(screen.getByText("Retry")).toBeTruthy();
  fireEvent.press(screen.getByLabelText("Close"));
  expect(screen.getByText("Retry")).toBeTruthy();
});

test.each(["updated", "unmounted"])(
  "a keyboard confirmation uses only the live frame's send handler (%s)",
  async (change) => {
    const alert = jest.spyOn(Alert, "alert").mockImplementation(() => {});
    const original = jest
      .fn<() => Promise<"accepted">>()
      .mockResolvedValue("accepted");
    const latest = jest
      .fn<() => Promise<"accepted">>()
      .mockResolvedValue("accepted");
    const visual = (send: typeof original) => (
      <WidgetSendContext.Provider value={send}>
        {card()}
      </WidgetSendContext.Provider>
    );
    const view = render(visual(original));
    message({ type: "prompt", keyboard: true, text: "Compare" });
    expect(alert).toHaveBeenCalledTimes(1);
    if (change === "updated") view.rerender(visual(latest));
    else view.unmount();
    await act(async () => {
      alert.mock.calls[0]?.[2]?.[1]?.onPress?.();
    });
    expect(original).not.toHaveBeenCalled();
    expect(latest).toHaveBeenCalledTimes(change === "updated" ? 1 : 0);
  },
);

test("uses the selected instance path for the runtime, policy and libraries", () => {
  const base = "https://chat.example/team/onyx/widget-libs/";
  const visual = render(card('<script src="/widget-libs/chart.js"></script>'));
  const html = frame().props.source.html;
  expect(html.includes(base + "frame.js")).toBe(true);
  expect(html.includes(base + "chart.js")).toBe(true);
  expect(html.includes("script-src 'unsafe-inline' " + base)).toBe(true);
  expect(html.includes("https://chat.example/widget-libs/")).toBe(false);
  visual.unmount();
  render(card("loading", "streaming"));
  expect(frame().props.source.html.includes(base + "morphdom.js")).toBe(true);
});

test("keeps delimiters in the instance path out of policy and script syntax", () => {
  mockInstance.mockReturnValueOnce(
    "https://chat.example/acme%20team/a;b,it's&x",
  );
  render(card());
  const html = frame().props.source.html;
  expect(
    html.includes(
      "https://chat.example/acme%20team/a%3Bb%2Cit%27s%26x/widget-libs/frame.js",
    ),
  ).toBe(true);
  expect(html.includes("a;b,it's&x")).toBe(false);
});

const DIL = '<card title="Loan"><metric label="Rate" value={5}/></card>';

test("a card keeps its values between the answer and full screen", () => {
  render(<DilCard code={DIL} cacheKey="card" question="Is it $5k?" />);
  const html = () =>
    screen
      .getAllByTestId("frame", { includeHiddenElements: true })
      .map((view) => String(view.props.source.html));
  expect(html()[0]).toContain('"question":"Is it $5k?"');
  message({ type: "cardState", json: '[["seats",2]]' });
  const inline = frame();
  fireEvent.press(screen.getByLabelText("Expand"));
  expect(html()[1]).toContain(JSON.stringify('[["seats",2]]'));
  const full = screen.getAllByTestId("frame", {
    includeHiddenElements: true,
  })[1]!;
  fireEvent(full, "message", {
    nativeEvent: {
      data: JSON.stringify({
        secret: "test-secret",
        type: "cardState",
        json: '[["seats",3]]',
      }),
    },
  });
  fireEvent.press(screen.getByLabelText("Close"));
  expect(frame()).not.toBe(inline);
  expect(html()[0]).toContain(JSON.stringify('[["seats",3]]'));
});

test.each<["ios" | "android", object]>([
  ["ios", { url: "file:///cache/chart.csv" }],
  ["android", { title: "chart.csv", message: "a,1" }],
])("a card's data opens the share sheet on %s", async (os, shared) => {
  const platform = jest.replaceProperty(Platform, "OS", os);
  const share = jest
    .spyOn(Share, "share")
    .mockResolvedValue({ action: "sharedAction" });
  const csv = { type: "csv", name: "chart.csv", text: "a,1" };
  const view = render(card());
  fireEvent(frame(), "touchEnd");
  message(csv);
  expect(share).not.toHaveBeenCalled();
  view.unmount();
  render(<DilCard code={DIL} cacheKey="card" />);
  message(csv);
  expect(share).not.toHaveBeenCalled();
  fireEvent(frame(), "touchEnd");
  await act(async () => message(csv));
  expect(share).toHaveBeenCalledWith(shared);
  if (os === "ios") expect(mockWrite).toHaveBeenCalledWith("a,1");
  platform.restore();
});

test("shares the data of a chart with long labels", async () => {
  const share = jest
    .spyOn(Share, "share")
    .mockResolvedValue({ action: "sharedAction" });
  render(<DilCard code={DIL} cacheKey="card" />);
  fireEvent(frame(), "touchEnd");
  await act(async () =>
    message({ type: "csv", name: "chart.csv", text: "x".repeat(240 * 2048) }),
  );
  expect(share).toHaveBeenCalledTimes(1);
});

test("says when the data cannot be shared", async () => {
  jest.spyOn(Share, "share").mockRejectedValue(new Error("denied"));
  const error = jest.spyOn(toast, "error");
  render(<DilCard code={DIL} cacheKey="card" />);
  fireEvent(frame(), "touchEnd");
  await act(async () =>
    message({ type: "csv", name: "chart.csv", text: "a,1" }),
  );
  expect(error).toHaveBeenCalled();
});
