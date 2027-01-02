/**
 * @jest-environment jsdom
 */
import { readFileSync } from "node:fs";
import path from "node:path";
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

interface PageOnyx {
  applyChartTheme(Chart: unknown): void;
}

interface ChartPlugin {
  id: string;
  beforeUpdate?(chart: unknown): void;
}

// A page in the page look, with four tabs.
const PAGE = /<body>([\s\S]*)<\/body>/.exec(
  readFileSync(
    path.join(__dirname, "__fixtures__/hosted-page-tabs.html"),
    "utf8"
  )
)![1]!;

// What the bridge posted while the page loaded.
let loadMessages: Array<{ type: string }> = [];
const resized = jest.fn();
// Chart.js as far as the page's chart theme reads it.
const Chart = {
  defaults: {
    font: {},
    elements: { bar: {}, line: {}, point: {}, arc: {} },
    datasets: { bar: {}, line: {} as Record<string, unknown> },
    scale: { grid: {}, border: {}, ticks: {} },
    scales: {
      category: { ticks: {}, border: {} },
      linear: { ticks: {} },
    },
    plugins: {
      legend: { position: "", labels: { generateLabels: () => [] } },
      tooltip: {},
    },
  },
  instances: {} as Record<string, { canvas: Element | null; resize(): void }>,
  plugins: [] as ChartPlugin[],
  register(plugin: ChartPlugin) {
    Chart.plugins.push(plugin);
  },
};

const tabs = () =>
  Array.from(document.querySelectorAll<HTMLElement>('[role="tab"]'));
const shown = () =>
  Array.from(
    document.querySelectorAll<HTMLElement>('[role="tabpanel"]'),
    (panel) => panel.hidden
  ).indexOf(false);
const press = (key: string) =>
  document.activeElement!.dispatchEvent(
    new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true })
  );

beforeAll(() => {
  const posted = jest.spyOn(window, "postMessage").mockImplementation();
  Object.assign(window, {
    ResizeObserver: class {
      observe() {}
    },
  });
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    page: true,
    secret: "frame-secret",
    theme: { mode: "light", variables: {} },
  });
  document.body.innerHTML = PAGE;
  document.dispatchEvent(new Event("DOMContentLoaded"));
  loadMessages = posted.mock.calls.map(([message]) => message);
});

test("a hosted page scrolls inside its frame and reports no size", () => {
  expect(document.documentElement.style.overflowY).toBe("auto");
  expect(loadMessages).toContainEqual({
    secret: "frame-secret",
    type: "ready",
  });
  expect(loadMessages.map((message) => message.type)).not.toContain("size");
});

test("a page's tabs show one panel each, from their roles alone", () => {
  // The page loads on its selected tab, which alone takes the Tab key.
  expect(shown()).toBe(0);
  expect(tabs().map((tab) => tab.tabIndex)).toEqual([0, -1, -1, -1]);
  expect(tabs().map((tab) => tab.getAttribute("aria-selected"))).toEqual([
    "true",
    "false",
    "false",
    "false",
  ]);

  // A chart that was drawn in a hidden panel takes its size when it shows.
  Chart.instances.sales = {
    canvas: document.getElementById("visitors"),
    resize: resized,
  };
  (window as unknown as { onyx: PageOnyx }).onyx.applyChartTheme(Chart);
  tabs()[2]!.click();
  expect(shown()).toBe(2);
  expect(tabs()[2]).toHaveAttribute("aria-selected", "true");
  expect(tabs()[0]).toHaveAttribute("aria-selected", "false");
  expect(resized).not.toHaveBeenCalled();
  tabs()[3]!.click();
  expect(shown()).toBe(3);
  expect(resized).toHaveBeenCalledTimes(1);
});

test("the arrow, Home and End keys move between a page's tabs", () => {
  tabs()[0]!.click();
  tabs()[0]!.focus();
  press("ArrowRight");
  expect(document.activeElement).toBe(tabs()[1]);
  expect(shown()).toBe(1);
  press("ArrowLeft");
  press("ArrowLeft");
  expect(document.activeElement).toBe(tabs()[3]);
  expect(shown()).toBe(3);
  press("ArrowRight");
  expect(shown()).toBe(0);
  press("End");
  expect(shown()).toBe(3);
  press("Home");
  expect(shown()).toBe(0);
  expect(tabs().map((tab) => tab.tabIndex)).toEqual([0, -1, -1, -1]);
  // Another key, also one that an object has by itself, moves nothing.
  expect(press("toString")).toBe(true);
  expect(press("a")).toBe(true);
  expect(shown()).toBe(0);
});

test("a page's charts take the page look", () => {
  const d = Chart.defaults;
  expect(d.plugins.legend).toMatchObject({
    position: "top",
    align: "start",
    labels: { font: { size: 12 } },
  });
  expect(d.elements).toMatchObject({
    bar: { borderRadius: 2 },
    line: { borderWidth: 1.5 },
    point: { radius: 3 },
  });
  expect(d.datasets.bar).toMatchObject({ maxBarThickness: 40 });
  expect(d.scales.category.border).toEqual({ display: false });
});

test("a page's dot takes its line's colour, set on the dataset", () => {
  (window as unknown as { onyx: PageOnyx }).onyx.applyChartTheme(Chart);
  const dots = Chart.plugins.find((plugin) => plugin.id === "onyxPointColor")!;
  const line: Record<string, unknown> = {
    borderColor: "var(--color-series-2)",
  };
  const own = { borderColor: "red", pointBackgroundColor: "white" };
  const bars: Record<string, unknown> = { type: "bar", borderColor: "red" };
  const chart = {
    config: { type: "line", options: {} },
    data: { datasets: [line, own, bars] },
  };
  dots.beforeUpdate!(chart);
  expect(line.pointBackgroundColor).toBe("var(--color-series-2)");
  expect(own.pointBackgroundColor).toBe("white");
  expect(bars.pointBackgroundColor).toBeUndefined();
  // The dot follows a later line colour, until the page sets a dot colour.
  line.borderColor = "var(--color-series-5)";
  dots.beforeUpdate!(chart);
  expect(line.pointBackgroundColor).toBe("var(--color-series-5)");
  line.pointBackgroundColor = "black";
  line.borderColor = "var(--color-series-1)";
  dots.beforeUpdate!(chart);
  expect(line.pointBackgroundColor).toBe("black");
  // A dot colour in the chart's line options wins, also when it comes later.
  const followed: Record<string, unknown> = { borderColor: "red" };
  const options: Record<string, unknown> = {};
  const later = {
    config: { type: "line", options },
    data: { datasets: [followed] },
  };
  dots.beforeUpdate!(later);
  expect(followed.pointBackgroundColor).toBe("red");
  options.datasets = { line: { pointBackgroundColor: "blue" } };
  dots.beforeUpdate!(later);
  expect(followed.pointBackgroundColor).toBeUndefined();
  options.datasets = {};
  dots.beforeUpdate!(later);
  expect(followed.pointBackgroundColor).toBe("red");
  expect(Chart.defaults.datasets.line.pointBackgroundColor).toBeUndefined();
});
