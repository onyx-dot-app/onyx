/**
 * @jest-environment jsdom
 */
import morphdom from "morphdom";
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

interface OnyxApi {
  theme: { mode: string; variables: Record<string, string> };
  onThemeChange(callback: (theme: unknown) => void): void;
  applyChartTheme(Chart: unknown): void;
  sendPrompt(text: unknown): void;
}

const SECRET = "frame-secret";
const VARIABLES = {
  "--color-text": "#000000",
  "--color-text-muted": "#666666",
  "--color-border": "#eeeeee",
  "--color-background": "#fafafa",
  "--color-series-1": "#111111",
  "--color-series-2": "#222222",
  "--font-sans": "Hanken",
};

// In a test window, the frame's parent is the window itself.
const posted = jest.fn();
const onyx = () => (window as unknown as { onyx: OnyxApi }).onyx;

function fromParent(data: unknown) {
  window.dispatchEvent(new MessageEvent("message", { data, source: window }));
}

const windowListeners: Array<[string, unknown]> = [];

beforeAll(() => {
  jest.useFakeTimers();
  const addEventListener = window.addEventListener.bind(window);
  jest
    .spyOn(window, "addEventListener")
    .mockImplementation((type, listener, options) => {
      windowListeners.push([type, options]);
      addEventListener(type, listener, options);
    });
  jest.spyOn(window, "postMessage").mockImplementation(posted);
  Object.assign(window, {
    morphdom,
    RTCPeerConnection: class {},
    RTCDataChannel: class {},
    matchMedia: () => ({ matches: true }),
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
  });
  // The bridge runs as the frame's first script.
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    secret: SECRET,
    theme: { mode: "light", variables: VARIABLES },
  });
});

beforeEach(() => posted.mockClear());

test("removes WebRTC before the visual's code runs", () => {
  expect("RTCPeerConnection" in window).toBe(false);
  expect("RTCDataChannel" in window).toBe(false);
});

test("marks every message with the frame's secret", () => {
  document.dispatchEvent(new Event("DOMContentLoaded"));
  expect(posted).toHaveBeenCalledWith({ secret: SECRET, type: "ready" }, "*");
  expect(posted).toHaveBeenCalledWith(
    { secret: SECRET, type: "size", height: expect.any(Number) },
    "*"
  );
  onyx().sendPrompt(42);
  expect(posted).toHaveBeenCalledWith(
    { secret: SECRET, type: "prompt", text: "42" },
    "*"
  );
});

test("the visual's code cannot read the secret through a setter", () => {
  const seen: unknown[] = [];
  Object.defineProperty(Object.prototype, "secret", {
    configurable: true,
    set(value) {
      seen.push(value);
    },
  });
  try {
    onyx().sendPrompt("hi");
  } finally {
    delete (Object.prototype as { secret?: unknown }).secret;
  }
  expect(seen).toEqual([]);
});

test("says it is alive every second, and that it leaves, first", () => {
  jest.advanceTimersByTime(3000);
  expect(
    posted.mock.calls.filter(([message]) => message.type === "alive")
  ).toHaveLength(3);
  // In a browser, capture listeners at the target run first, in the order
  // added: the bridge's run before any the visual adds.
  expect(windowListeners).toEqual(
    expect.arrayContaining([
      ["pagehide", true],
      ["beforeunload", true],
    ])
  );
  window.dispatchEvent(new Event("pagehide"));
  window.dispatchEvent(new Event("beforeunload"));
  expect(
    posted.mock.calls.filter(([message]) => message.type === "leaving")
  ).toEqual([[{ secret: SECRET, type: "leaving" }, "*"]]);
});

test("reports an uncaught error without its text", () => {
  window.dispatchEvent(
    new ErrorEvent("error", { error: new Error("Enter your password") })
  );
  expect(posted).toHaveBeenCalledWith({ secret: SECRET, type: "error" }, "*");
});

test("takes messages only from the window that was its parent", () => {
  const callback = jest.fn();
  onyx().onThemeChange(callback);
  const theme = { mode: "dark", variables: { "--color-text": "#ffffff" } };
  window.dispatchEvent(
    new MessageEvent("message", { data: { type: "theme", ...theme } })
  );
  expect(callback).not.toHaveBeenCalled();

  fromParent({ type: "theme", ...theme });
  const root = document.documentElement;
  expect(root.style.getPropertyValue("--color-text")).toBe("#ffffff");
  expect(root.getAttribute("data-theme")).toBe("dark");
  expect(root.style.colorScheme).toBe("dark");
  expect(callback).toHaveBeenCalledWith(theme);
  expect(onyx().theme).toEqual(theme);
  fromParent({ type: "theme", mode: "light", variables: VARIABLES });
});

test("draws partial markup in place, then runs the scripts once, in order", () => {
  const log: string[] = [];
  (window as unknown as { log: string[] }).log = log;
  fromParent({ type: "render", code: '<p id="a">Rev</p>', final: false });
  const first = document.getElementById("a");
  expect(first?.textContent).toBe("Rev");

  fromParent({
    type: "render",
    code: '<p id="a">Revenue</p><p id="b">Q1</p>',
    final: false,
  });
  // The element that showed stays; the new one is added.
  expect(document.getElementById("a")).toBe(first);
  expect(first?.textContent).toBe("Revenue");
  expect(document.getElementById("b")?.textContent).toBe("Q1");
  expect(log).toEqual([]);

  const final =
    '<p id="a">Revenue</p><p id="b">Q1</p>' +
    "<script>log.push('one')</script>" +
    "<script>document.addEventListener('DOMContentLoaded', function () { log.push('loaded') })</script>" +
    "<script>log.push('two')</script>";
  fromParent({ type: "render", code: final, final: true });
  expect(document.getElementById("a")).toBe(first);
  expect(log).toEqual(["one", "two", "loaded"]);

  // The final render is the last.
  fromParent({ type: "render", code: final, final: true });
  fromParent({ type: "render", code: "<p>other</p>", final: false });
  expect(log).toEqual(["one", "two", "loaded"]);
  expect(document.getElementById("a")).toBe(first);
});

test("applies the Onyx chart theme and colours datasets without colours", () => {
  const plugins: Array<{ beforeUpdate(chart: unknown): void }> = [];
  const update = jest.fn();
  const Chart = {
    defaults: {
      font: {},
      elements: { bar: {}, line: {}, point: {}, arc: {} },
      datasets: { bar: {} },
      scale: { grid: {}, border: {}, ticks: {} },
      scales: { category: {} },
      plugins: {
        legend: { labels: {} },
        tooltip: {},
      },
    } as Record<string, any>,
    instances: { 0: { update } },
    register: (plugin: { beforeUpdate(chart: unknown): void }) =>
      plugins.push(plugin),
  };
  onyx().applyChartTheme(Chart);
  onyx().applyChartTheme(Chart);
  expect(plugins).toHaveLength(1);
  expect(Chart.defaults.font.family).toBe("Hanken");
  expect(Chart.defaults.color).toBe("#666666");
  expect(Chart.defaults.scale.grid.color).toBe("#eeeeee");
  expect(Chart.defaults.scale.border.display).toBe(false);
  expect(Chart.defaults.scales.category.grid.display).toBe(false);
  expect(Chart.defaults.elements.bar.borderRadius).toBe(4);

  const own = { data: [1], backgroundColor: "red" };
  const bars = { data: [1, 2] };
  const chart = {
    config: { type: "bar" },
    data: { datasets: [own, bars, { data: [3] }] },
  };
  plugins[0]!.beforeUpdate(chart);
  expect(own.backgroundColor).toBe("red");
  expect(bars).toMatchObject({
    backgroundColor: "#222222",
    borderColor: "#222222",
  });
  const pie = {
    config: { type: "pie" },
    data: { datasets: [{ data: [1, 2] }] },
  };
  plugins[0]!.beforeUpdate(pie);
  expect(pie.data.datasets[0]).toMatchObject({
    backgroundColor: ["#111111", "#222222"],
    borderColor: "#fafafa",
  });

  // A theme change themes the library again and redraws each chart.
  fromParent({
    type: "theme",
    mode: "dark",
    variables: { ...VARIABLES, "--color-text-muted": "#aaaaaa" },
  });
  expect(Chart.defaults.color).toBe("#aaaaaa");
  expect(update).toHaveBeenCalled();
});
