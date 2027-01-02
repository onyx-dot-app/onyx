/**
 * @jest-environment jsdom
 */
import morphdom from "morphdom";
import { BASE_STYLE } from "@/lib/widgets/baseStyle";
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

// A canvas context and gradient as the browser gives them: the bridge wraps
// their colour setters.
class Context2D {
  painted: string[] = [];
  set fillStyle(value: string) {
    this.painted.push(value);
  }
  get fillStyle() {
    return this.painted.at(-1) ?? "";
  }
  set strokeStyle(value: string) {
    this.painted.push(value);
  }
  get strokeStyle() {
    return this.painted.at(-1) ?? "";
  }
  set shadowColor(value: string) {
    this.painted.push(value);
  }
  get shadowColor() {
    return this.painted.at(-1) ?? "";
  }
}
const stops: string[] = [];
class Gradient {
  addColorStop(_offset: number, color: string) {
    stops.push(color);
  }
}
// What the probe element's colour computes to: jsdom resolves no var().
let resolved = "rgb(1, 2, 3)";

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
    CanvasRenderingContext2D: Context2D,
    CanvasGradient: Gradient,
    RTCPeerConnection: class {},
    RTCDataChannel: class {},
    matchMedia: () => ({ matches: true }),
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
  });
  const computed = window.getComputedStyle.bind(window);
  jest
    .spyOn(window, "getComputedStyle")
    .mockImplementation((element) =>
      element.tagName === "I"
        ? ({ color: resolved } as CSSStyleDeclaration)
        : computed(element)
    );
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
  window.dispatchEvent(new Event("error"));
  expect(posted).toHaveBeenCalledWith({ secret: SECRET, type: "error" }, "*");
});

test("a prompt needs a user action: events that a script makes do not count", () => {
  posted.mockClear();
  window.dispatchEvent(new MouseEvent("pointerdown"));
  window.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  onyx().sendPrompt("Sent by the visual's script");
  expect(posted).not.toHaveBeenCalledWith(
    expect.objectContaining({ type: "prompt" }),
    "*"
  );
  // The global is the same function, with the same gate.
  expect((window as unknown as { sendPrompt: unknown }).sendPrompt).toBe(
    onyx().sendPrompt
  );
});

test("a visual has no saved data", () => {
  expect((onyx() as unknown as { data: unknown }).data).toBeUndefined();
});

test("a web link asks the chat to open it, and the frame stays", () => {
  document.body.innerHTML =
    '<a id="web" href="https://example.com/docs">Docs</a>' +
    '<a id="script" href="javascript:void(0)">Run</a>' +
    '<a id="here" href="#part">Part</a>';
  const click = (id: string) => {
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    document.getElementById(id)!.dispatchEvent(event);
    return event.defaultPrevented;
  };
  expect(click("web")).toBe(true);
  expect(posted).toHaveBeenLastCalledWith(
    { secret: SECRET, type: "link", url: "https://example.com/docs" },
    "*"
  );
  posted.mockClear();
  // Another scheme stays in the frame and asks for nothing.
  expect(click("script")).toBe(true);
  expect(posted).not.toHaveBeenCalled();
  expect(click("here")).toBe(false);
  (window as unknown as { openLink(url: string): void }).openLink(
    "https://example.com/x"
  );
  expect(posted).toHaveBeenLastCalledWith(
    { secret: SECRET, type: "link", url: "https://example.com/x" },
    "*"
  );
  expect((window as unknown as { openLink: unknown }).openLink).toBe(
    (onyx() as unknown as { openLink: unknown }).openLink
  );
  document.body.innerHTML = "";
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
    window.dispatchEvent(new Event("error"));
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
  expect(root.getAttribute("data-mode")).toBe("dark");
  expect(root.style.colorScheme).toBe("dark");
  expect(callback).toHaveBeenCalledWith({ ...theme, reducedMotion: false });
  expect(onyx().theme).toEqual({ ...theme, reducedMotion: false });
  fromParent({ type: "theme", mode: "light", variables: VARIABLES });
});

test("follows the app's reduced motion: no fade, and the visual knows", () => {
  const animate = jest.fn();
  Object.assign(Element.prototype, { animate });
  fromParent({ type: "render", code: "<p>Faded</p>", final: false });
  expect(animate).toHaveBeenCalled();

  animate.mockClear();
  fromParent({
    type: "theme",
    mode: "light",
    variables: VARIABLES,
    reducedMotion: true,
  });
  expect(document.documentElement.getAttribute("data-motion")).toBe("reduced");
  expect(onyx().theme).toMatchObject({ reducedMotion: true });
  fromParent({
    type: "render",
    code: "<p>Faded</p><p>Still</p>",
    final: false,
  });
  expect(animate).not.toHaveBeenCalled();

  fromParent({ type: "theme", mode: "light", variables: VARIABLES });
  expect(document.documentElement.hasAttribute("data-motion")).toBe(false);
  delete (Element.prototype as { animate?: unknown }).animate;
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

  // Inline handlers wait for the final render, also where a regex would
  // miss them.
  fromParent({
    type: "render",
    code:
      '<p id="a">Revenue</p><p id="b">Q1</p>' +
      '<button title="a>b" onclick="go()">Go</button><a/onclick="go()">Link</a>' +
      '<img src="data:," ONERROR="go()">',
    final: false,
  });
  expect(
    Array.from(document.body.querySelectorAll("*"), (element) =>
      element.getAttributeNames().filter((name) => /^on/i.test(name))
    ).flat()
  ).toEqual([]);
  expect(document.querySelector("button")?.getAttribute("title")).toBe("a>b");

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

test("a canvas paints CSS variables and color-mix() as their theme colours", () => {
  const context = new Context2D();
  context.fillStyle = "var(--color-accent)";
  context.strokeStyle =
    "color-mix(in srgb, var(--color-series-1) 14%, transparent)";
  context.shadowColor = "#123456";
  new Gradient().addColorStop(0, "var(--color-accent)");
  expect(context.painted).toEqual(["rgb(1, 2, 3)", "rgb(1, 2, 3)", "#123456"]);
  expect(stops).toEqual(["rgb(1, 2, 3)"]);

  // A theme change resolves the colours again.
  resolved = "rgb(9, 9, 9)";
  context.fillStyle = "var(--color-accent)";
  expect(context.painted.at(-1)).toBe("rgb(1, 2, 3)");
  fromParent({ type: "theme", mode: "dark", variables: VARIABLES });
  context.fillStyle = "var(--color-accent)";
  expect(context.painted.at(-1)).toBe("rgb(9, 9, 9)");
  fromParent({ type: "theme", mode: "light", variables: VARIABLES });
});

test("adds the diagram arrowhead outside the body", () => {
  const marker = document.getElementById("onyx-arrow");
  expect(marker?.tagName).toBe("marker");
  expect(document.body.contains(marker)).toBe(false);
});

function fakeChart() {
  const plugins: Array<{
    id: string;
    beforeUpdate?(chart: unknown): void;
    afterInit?(chart: unknown): void;
    afterUpdate?(chart: unknown): void;
    afterDestroy?(chart: unknown): void;
    afterDatasetsDraw?(chart: unknown): void;
  }> = [];
  const update = jest.fn();
  const Chart = {
    defaults: {
      font: {},
      elements: { bar: {}, line: {}, point: {}, arc: {} },
      datasets: { bar: {} },
      scale: { grid: {}, border: {}, ticks: {} },
      scales: { category: { ticks: {} }, linear: { ticks: {} } },
      plugins: {
        legend: {
          labels: {
            generateLabels: () => [
              { datasetIndex: 0, fillStyle: "fill", strokeStyle: "line" },
            ],
          },
        },
        tooltip: {},
      },
    } as Record<string, any>,
    instances: { 0: { update } },
    helpers: { color: jest.fn() },
    register: (plugin: (typeof plugins)[number]) => plugins.push(plugin),
  };
  return { Chart, plugins, update };
}

test("applies the Onyx chart theme as CSS colours and colours datasets without colours", () => {
  const { Chart, plugins, update } = fakeChart();
  onyx().applyChartTheme(Chart);
  onyx().applyChartTheme(Chart);
  expect(plugins.map((plugin) => plugin.id)).toEqual([
    "onyxHeight",
    "onyxTable",
    "onyxEndLabel",
    "onyxSeries",
  ]);
  const d = Chart.defaults;
  expect(d.font.family).toBe("Hanken");
  expect(d.color).toBe("var(--color-text-muted)");
  expect(d.scale.grid.color).toBe("var(--color-border)");
  expect(d.scale.border.display).toBe(false);
  expect(d.scales.linear.ticks.maxTicksLimit).toBe(6);
  expect(d.scales.category).toMatchObject({
    grid: { display: false },
    border: { display: true, color: "var(--color-series-muted)" },
    ticks: { maxRotation: 0 },
  });
  expect(d.datasets.bar.maxBarThickness).toBe(20);
  expect(d.plugins.legend).toMatchObject({
    position: "bottom",
    align: "start",
    labels: {
      usePointStyle: false,
      boxWidth: 10,
      boxHeight: 10,
      borderRadius: 2,
    },
  });
  expect(d.plugins.tooltip.backgroundColor).toBe("var(--color-text)");
  // A line's legend swatch is solid.
  expect(
    d.plugins.legend.labels.generateLabels({
      config: { type: "line" },
      data: { datasets: [{}] },
    })
  ).toEqual([
    { datasetIndex: 0, fillStyle: "line", strokeStyle: "line", lineWidth: 0 },
  ]);

  const series = plugins.find((plugin) => plugin.id === "onyxSeries")!;
  const own = { data: [1], backgroundColor: "red" };
  const bars = { data: [1, 2] };
  series.beforeUpdate!({
    config: { type: "bar" },
    data: { datasets: [own, bars] },
  });
  expect(own.backgroundColor).toBe("red");
  expect(bars).toMatchObject({
    backgroundColor: "var(--color-series-2)",
    borderColor: "var(--color-series-2)",
  });
  // A colour that the visual sets later, such as a highlight, stays.
  const highlight = ["var(--color-series-2)", "var(--color-series-5)"];
  (bars as Record<string, unknown>).backgroundColor = highlight;
  series.beforeUpdate!({
    config: { type: "bar" },
    data: { datasets: [own, bars] },
  });
  expect(bars).toMatchObject({ backgroundColor: highlight });
  const line = { data: [1, 2] };
  series.beforeUpdate!({
    config: { type: "line" },
    data: { datasets: [line] },
  });
  expect(line).toMatchObject({
    backgroundColor:
      "color-mix(in srgb, var(--color-series-1) 14%, transparent)",
    borderColor: "var(--color-series-1)",
  });
  const pie = {
    config: { type: "pie" },
    data: { datasets: [{ data: [1, 2] }] },
  };
  series.beforeUpdate!(pie);
  expect(pie.data.datasets[0]).toMatchObject({
    backgroundColor: ["var(--color-series-1)", "var(--color-series-2)"],
    borderColor: "var(--color-background)",
  });

  // A theme change redraws each chart, which resolves its colours again.
  fromParent({ type: "theme", mode: "dark", variables: VARIABLES });
  expect(update).toHaveBeenCalled();
});

test("a chart that the visual rebuilds keeps a live table view", () => {
  const { Chart, plugins } = fakeChart();
  onyx().applyChartTheme(Chart);
  const table = plugins.find((plugin) => plugin.id === "onyxTable")!;
  document.body.innerHTML =
    '<div class="card"><div class="chart"><canvas id="c"></canvas></div></div>';
  const chart = (values: number[]) => ({
    canvas: document.getElementById("c")!,
    data: { labels: ["Q1"], datasets: [{ label: "Revenue", data: values }] },
    getDatasetMeta: () => ({
      controller: {
        getLabelAndValue: (row: number) => ({ value: String(values[row]) }),
      },
    }),
    legend: { top: 200, options: { display: false } },
  });
  const cells = () =>
    document.querySelector(".onyx-chart-table tbody td + td")?.textContent;

  const first = chart([1]);
  table.afterInit!(first);
  document.querySelector<HTMLButtonElement>('[aria-label="Table"]')!.click();
  expect(cells()).toBe("1");

  // destroy() and new Chart(): the new chart's values, still as a table.
  table.afterDestroy!(first);
  const second = chart([2]);
  table.afterInit!(second);
  table.afterUpdate!(second);
  expect(document.querySelectorAll(".onyx-view-toggle")).toHaveLength(1);
  expect(cells()).toBe("2");

  // The visual replaced the chart's markup without destroy().
  document.querySelector(".chart")!.innerHTML = '<canvas id="c"></canvas>';
  const third = chart([3]);
  table.afterInit!(third);
  table.afterUpdate!(third);
  expect(document.querySelectorAll(".onyx-view-toggle")).toHaveLength(1);
  expect(cells()).toBe("3");
  document.body.innerHTML = "";
});

test("a chart in a card switches to a table of its values", () => {
  const { Chart, plugins } = fakeChart();
  onyx().applyChartTheme(Chart);
  const table = plugins.find((plugin) => plugin.id === "onyxTable")!;
  document.body.innerHTML =
    '<div class="card"><h3>Revenue</h3><div class="chart"><canvas id="in"></canvas></div></div>' +
    '<div class="chart"><canvas id="out"></canvas></div>';
  const chart = (id: string) => {
    const data: {
      labels: string[];
      datasets: Array<{ label: string; data: unknown[] }>;
    } = {
      labels: ["Q1", "Q2"],
      datasets: [{ label: "Revenue", data: [120, 150] }],
    };
    return {
      canvas: document.getElementById(id)!,
      data,
      // Chart.js's text for a point: the value of a number or an object.
      getDatasetMeta: (index: number) => ({
        controller: {
          getLabelAndValue: (row: number) => {
            const point = data.datasets[index]!.data[row];
            const value =
              typeof point === "number" ? point : (point as { y: number }).y;
            return { value: `${value}k` };
          },
        },
      }),
    };
  };
  const outside = chart("out");
  table.afterInit!(outside);
  expect(document.querySelectorAll(".onyx-view-toggle")).toHaveLength(0);

  const inCard = chart("in");
  table.afterInit!(inCard);
  const toggle = document.querySelector(".card > .onyx-view-toggle")!;
  const [chartButton, tableButton] = Array.from(
    toggle.querySelectorAll("button")
  );
  expect(chartButton).toHaveAttribute("aria-label", "Chart");
  expect(chartButton).toHaveAttribute("aria-pressed", "true");
  const view = document.querySelector<HTMLElement>(".onyx-chart-table")!;
  expect(view.hidden).toBe(true);

  tableButton!.click();
  expect(tableButton).toHaveAttribute("aria-pressed", "true");
  expect(view.hidden).toBe(false);
  expect(view.parentElement).toHaveClass("onyx-table-view");
  expect(
    Array.from(view.querySelectorAll("tr"), (row) =>
      Array.from(row.children, (cell) => cell.textContent)
    )
  ).toEqual([
    ["Category", "Revenue"],
    ["Q1", "120k"],
    ["Q2", "150k"],
  ]);

  // New data refills the open table.
  inCard.data.datasets[0]!.data = [1, 2];
  table.afterUpdate!(inCard);
  expect(view.querySelector("tbody td + td")?.textContent).toBe("1k");

  // Points as objects, and a missing point.
  inCard.data.datasets[0]!.data = [{ x: "Q1", y: 7 }];
  table.afterUpdate!(inCard);
  expect(
    Array.from(view.querySelectorAll("tbody td + td"), (td) => td.textContent)
  ).toEqual(["7k", ""]);

  chartButton!.click();
  expect(view.hidden).toBe(true);
  expect(view.parentElement).not.toHaveClass("onyx-table-view");

  // A chart that the visual destroys while its table shows gives its box
  // back to the next chart, which may have no table view.
  tableButton!.click();
  const box = view.parentElement!;
  table.afterDestroy!(inCard);
  expect(box).not.toHaveClass("onyx-table-view");
  document.body.innerHTML = "";
});

// jsdom lays nothing out, so these read what the base styles give each box:
// a box that keeps its height and its chart, under a table that lies over it.
describe("the table view of a chart", () => {
  const style = document.createElement("style");
  const table = () => {
    const { Chart, plugins } = fakeChart();
    onyx().applyChartTheme(Chart);
    return plugins.find((plugin) => plugin.id === "onyxTable")!;
  };
  const chart = (id: string, labels = ["Q1", "Q2"]) => ({
    canvas: document.getElementById(id)!,
    data: {
      labels,
      datasets: [{ label: "Revenue", data: labels.map(() => 1) }],
    },
    getDatasetMeta: () => ({
      controller: { getLabelAndValue: () => ({ value: "1" }) },
    }),
  });
  const css = (element: Element, property: string) =>
    getComputedStyle(element).getPropertyValue(property);
  const button = (card: Element, label: string) =>
    card.querySelector<HTMLButtonElement>(`[aria-label="${label}"]`)!;

  beforeEach(() => {
    style.textContent = BASE_STYLE + ".tall { height: 320px; }";
    document.head.appendChild(style);
    document.body.innerHTML =
      '<div class="grid">' +
      '<div class="card" id="one"><h3>Revenue</h3><div class="chart"><canvas id="a"></canvas></div></div>' +
      '<div class="card" id="two"><h3>Costs</h3><div class="chart tall"><canvas id="b"></canvas></div></div>' +
      "</div><p id='below'>Below</p>";
  });
  afterEach(() => {
    style.remove();
    document.body.innerHTML = "";
  });

  test.each([
    ["a", "260px"],
    ["b", "320px"],
  ])("takes the box of chart %s, which keeps its %s", (id, height) => {
    const plugin = table();
    plugin.afterInit!(chart(id));
    const canvas = document.getElementById(id)!;
    const box = canvas.parentElement!;
    const card = box.parentElement!;
    expect(css(box, "height")).toBe(height);

    button(card, "Table").click();
    const view = box.querySelector(".onyx-chart-table")!;
    expect(css(box, "height")).toBe(height);
    // The chart keeps its place, unseen, so its box follows it as before.
    expect(css(canvas, "display")).not.toBe("none");
    expect(css(canvas, "visibility")).toBe("hidden");
    // The table lies over the box and scrolls in it.
    expect(css(view, "position")).toBe("absolute");
    expect(css(view, "inset")).toBe("0");
    expect(css(view, "overflow")).toBe("auto");
    expect(css(view, "max-height")).toBe("");
    expect(css(view.querySelector("th")!, "position")).toBe("sticky");
    // The frame sets no size by script, so a resize needs nothing from it.
    expect(box.getAttribute("style")).toBeNull();
    expect(view.getAttribute("style")).toBeNull();

    button(card, "Chart").click();
    expect(css(box, "height")).toBe(height);
    expect(css(canvas, "visibility")).not.toBe("hidden");
  });

  test("changes nothing outside its card", () => {
    const plugin = table();
    plugin.afterInit!(chart("a"));
    plugin.afterInit!(chart("b"));
    const one = document.getElementById("one")!;
    const outside = () => [
      document.getElementById("two")!.outerHTML,
      document.getElementById("below")!.outerHTML,
      one.getAttribute("class"),
      one.getAttribute("style"),
      one.parentElement!.getAttribute("style"),
      document.body.getAttribute("style"),
    ];
    const before = outside();
    button(one, "Table").click();
    expect(outside()).toEqual(before);
    button(one, "Chart").click();
    expect(outside()).toEqual(before);
  });

  test("is a scroll area that the keyboard reaches", () => {
    const plugin = table();
    plugin.afterInit!(chart("a"));
    button(document.getElementById("one")!, "Table").click();
    const view = document.querySelector<HTMLElement>(".onyx-chart-table")!;
    expect(view.tabIndex).toBe(0);
    expect(view).toHaveAttribute("role", "region");
    expect(view).toHaveAttribute("aria-label", "Table");
    expect(BASE_STYLE).toContain(
      ".onyx-chart-table:focus-visible { outline: 2px solid var(--color-accent);"
    );
  });

  test("keeps the box and the reader's place when the page draws the chart again", () => {
    const plugin = table();
    const months = Array.from({ length: 30 }, (_, month) => `M${month}`);
    const first = chart("a", months);
    plugin.afterInit!(first);
    const card = document.getElementById("one")!;
    const box = document.getElementById("a")!.parentElement!;
    button(card, "Table").click();
    const view = box.querySelector<HTMLElement>(".onyx-chart-table")!;
    view.scrollTop = 120;

    plugin.afterUpdate!(first);
    expect(view.scrollTop).toBe(120);
    expect(css(box, "height")).toBe("260px");

    // destroy() and new Chart() while the table shows.
    plugin.afterDestroy!(first);
    plugin.afterInit!(chart("a", months));
    expect(box).toHaveClass("onyx-table-view");
    expect(css(box, "height")).toBe("260px");
    expect(css(document.getElementById("a")!, "visibility")).toBe("hidden");
    expect(box.querySelectorAll(".onyx-chart-table")).toHaveLength(1);
  });
});

test("a dataset's end label is drawn at its last point, where the chart has room", () => {
  const { Chart, plugins } = fakeChart();
  onyx().applyChartTheme(Chart);
  const plugin = plugins.find((entry) => entry.id === "onyxEndLabel")!;
  const drawn: Array<{ text: string; x: number; y: number; align: string }> =
    [];
  const ctx = {
    font: "",
    fillStyle: "",
    textAlign: "",
    textBaseline: "",
    save() {},
    restore() {},
    measureText: (text: string) => ({ width: text.length * 6 }),
    fillText(text: string, x: number, y: number) {
      drawn.push({ text, x, y, align: this.textAlign });
    },
  };
  const points = [
    [
      { x: 10, y: 50 },
      { x: 300, y: 50 },
    ],
    [
      { x: 10, y: 90 },
      { x: 60, y: 80 },
      { x: 110, y: NaN, skip: true },
    ],
    [{ x: 10, y: 20 }],
    [{ x: 10, y: 30 }],
  ];
  plugin.afterDatasetsDraw!({
    ctx,
    chartArea: { right: 300 },
    data: {
      datasets: [
        { endLabel: "Target 55" },
        { endLabel: "61" },
        { endLabel: "Hidden" },
        { label: "No end label" },
      ],
    },
    isDatasetVisible: (index: number) => index !== 2,
    getDatasetMeta: (index: number) => ({ data: points[index] }),
  });
  expect(drawn).toEqual([
    // At the chart's edge: above the line, ending at the point.
    { text: "Target 55", x: 292, y: 45, align: "right" },
    // After the last point that has a value.
    { text: "61", x: 68, y: 80, align: "left" },
  ]);
  expect(ctx.fillStyle).toBe("var(--color-text-muted)");
});
