import { render, screen } from "@tests/setup/test-utils";
import type { ChartElement } from "@/lib/filePreview/slides";
import { EMU_PER_PX } from "@/lib/filePreview/slides";
import SlideChart from "@/sections/file-preview/SlideChart";

function chart(overrides: Partial<ChartElement>): ChartElement {
  return {
    kind: "chart",
    x: 0,
    y: 0,
    w: 400 * EMU_PER_PX,
    h: 300 * EMU_PER_PX,
    rotation: 0,
    chart_type: "column",
    stacked: false,
    title: null,
    categories: ["Q1", "Q2", "Q3"],
    series: [{ name: "Profit", values: [10, -5, 20], color: null }],
    data_labels: true,
    legend: false,
    ...overrides,
  };
}

function texts(container: HTMLElement): string[] {
  return Array.from(container.querySelectorAll("text")).map(
    (node) => node.textContent ?? ""
  );
}

function num(node: Element, name: string): number {
  return Number(node.getAttribute(name));
}

describe("SlideChart", () => {
  test.each([["column"], ["bar"]] as const)(
    "a %s chart draws a negative bar on the other side of the zero line",
    (chartType) => {
      const { container } = render(
        <SlideChart chart={chart({ chart_type: chartType })} accents={[]} />
      );
      const axis = container.querySelector("line");
      const [gain, loss] = Array.from(container.querySelectorAll("rect"));
      if (!axis || !gain || !loss) throw new Error("Expected the bars");

      expect(texts(container)).toEqual(
        expect.arrayContaining(["10", "-5", "20"])
      );
      if (chartType === "column") {
        const zeroY = num(axis, "y1");
        expect(num(loss, "height")).toBeGreaterThan(0);
        expect(num(loss, "y")).toBeCloseTo(zeroY);
        expect(num(gain, "y") + num(gain, "height")).toBeCloseTo(zeroY);
      } else {
        const zeroX = num(axis, "x1");
        expect(num(loss, "width")).toBeGreaterThan(0);
        expect(num(loss, "x") + num(loss, "width")).toBeCloseTo(zeroX);
        expect(num(gain, "x")).toBeCloseTo(zeroX);
      }
    }
  );

  test("a stacked column chart stacks negative values below the zero line", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          stacked: true,
          categories: ["Q1"],
          series: [
            { name: "A", values: [-4], color: null },
            { name: "B", values: [-6], color: null },
          ],
        })}
        accents={[]}
      />
    );
    const axis = container.querySelector("line");
    const [first, second] = Array.from(container.querySelectorAll("rect"));
    if (!axis || !first || !second) throw new Error("Expected the bars");

    expect(num(first, "height")).toBeGreaterThan(0);
    expect(num(second, "height")).toBeCloseTo(num(first, "height") * 1.5);
    expect(num(first, "y")).toBeCloseTo(num(axis, "y1"));
    expect(num(second, "y")).toBeCloseTo(
      num(first, "y") + num(first, "height")
    );
  });

  test("a line chart labels each point with its own value after a blank cell", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          chart_type: "line",
          series: [{ name: "Profit", values: [10, null, 30], color: null }],
        })}
        accents={[]}
      />
    );

    expect(texts(container)).toEqual(["Q1", "Q2", "Q3", "10", "30"]);
  });

  test.each([
    ["line", 0],
    ["area", 2],
  ] as const)("a %s chart leaves a gap at a blank cell", (chartType, areas) => {
    const { container } = render(
      <SlideChart
        chart={chart({
          chart_type: chartType,
          categories: ["Q1", "Q2", "Q3", "Q4", "Q5"],
          series: [
            { name: "Profit", values: [10, 20, null, 30, 40], color: null },
          ],
        })}
        accents={[]}
      />
    );
    const counts = (selector: string) =>
      Array.from(container.querySelectorAll(selector)).map(
        (node) => node.getAttribute("points")?.split(" ").length
      );
    expect(counts("polyline")).toEqual([2, 2]);
    // Each area goes along the top, then back along the bottom.
    expect(counts("polygon")).toEqual(Array(areas).fill(4));
  });

  test("a label keeps the digits of a small value, not binary noise", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          series: [
            { name: "Rate", values: [0.01, 0.04, 0.1 + 0.2], color: null },
          ],
        })}
        accents={[]}
      />
    );
    expect(texts(container)).toEqual(["Q1", "Q2", "Q3", "0.01", "0.04", "0.3"]);
  });

  test("a stacked area chart starts each series on the total before it", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          chart_type: "area",
          stacked: true,
          categories: ["Q1", "Q2"],
          series: [
            { name: "A", values: [10, null], color: null },
            { name: "B", values: [20, 20], color: null },
          ],
        })}
        accents={[]}
      />
    );
    const axis = container.querySelector("line");
    const [lower, upper] = Array.from(
      container.querySelectorAll("polygon")
    ).map((node) =>
      (node.getAttribute("points") ?? "")
        .split(" ")
        .map((point) => Number(point.split(",")[1]))
    );
    if (!axis || !lower || !upper) throw new Error("Expected the areas");
    const zeroY = num(axis, "y1");
    const ten = zeroY - lower[0]!;

    // Along the top, then back along the bottom.
    expect(lower[1]).toBeCloseTo(zeroY);
    expect(upper[0]).toBeCloseTo(zeroY - 3 * ten);
    expect(upper[1]).toBeCloseTo(zeroY - 2 * ten);
    expect(upper[2]).toBeCloseTo(zeroY);
    expect(upper[3]).toBeCloseTo(zeroY - ten);
    // The scale holds the total, and a blank cell has no label.
    expect(upper[0]).toBeGreaterThan(0);
    expect(texts(container)).toEqual(["Q1", "Q2", "10", "20", "20"]);
  });

  test("a line with one point draws a marker", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          chart_type: "line",
          series: [{ name: "Profit", values: [null, 10, null], color: null }],
        })}
        accents={[]}
      />
    );
    expect(container.querySelectorAll("circle")).toHaveLength(1);
  });

  test("a blank bar has no label, and a zero has one", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          series: [{ name: "Profit", values: [10, null, 0], color: null }],
        })}
        accents={[]}
      />
    );
    expect(texts(container)).toEqual(["Q1", "Q2", "Q3", "10", "0"]);
  });

  test("a stacked column chart labels each segment in its middle", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          stacked: true,
          categories: ["Q1"],
          series: [
            { name: "A", values: [4], color: null },
            { name: "B", values: [6], color: null },
          ],
        })}
        accents={[]}
      />
    );
    const rects = Array.from(container.querySelectorAll("rect"));
    const labels = Array.from(container.querySelectorAll("text")).slice(1);
    expect(labels.map((node) => node.textContent)).toEqual(["4", "6"]);
    labels.forEach((label, index) => {
      const rect = rects[index]!;
      expect(num(label, "y")).toBeCloseTo(
        num(rect, "y") + num(rect, "height") / 2
      );
    });
  });

  test("a pie's legend names its categories in the colors of the slices", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          chart_type: "pie",
          legend: true,
          categories: ["Search", "Craft"],
          series: [{ name: "Share", values: [60, 40], color: null }],
        })}
        accents={["#111111", "#222222"]}
      />
    );
    expect(texts(container)).toEqual(["60", "40", "Craft", "Search"]);
    const fills = (selector: string) =>
      Array.from(container.querySelectorAll(selector)).map((node) =>
        node.getAttribute("fill")
      );
    expect(fills("path")).toEqual(["#111111", "#222222"]);
    expect(fills("rect")).toEqual(["#222222", "#111111"]);
  });

  test("a pie with no data labels has no text in its slices", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          chart_type: "pie",
          data_labels: false,
          categories: ["Search", "Craft"],
          series: [{ name: "Share", values: [60, 40], color: null }],
        })}
        accents={["#111111", "#222222"]}
      />
    );
    expect(texts(container)).toEqual([]);
  });

  test("a chart of one series shows its legend", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          chart_type: "column",
          data_labels: false,
          legend: true,
          categories: ["Search"],
          series: [{ name: "Engineers", values: [6], color: null }],
        })}
        accents={[]}
      />
    );
    expect(texts(container)).toContain("Engineers");
  });

  test("a blank cell of a pie has no label", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          chart_type: "pie",
          categories: ["Search", "Craft", "Other"],
          series: [{ name: "Share", values: [60, null, 40], color: null }],
        })}
        accents={["#111111", "#222222", "#333333"]}
      />
    );
    expect(texts(container)).toEqual(["60", "40"]);
  });

  test("a chart of many points draws", () => {
    const { container } = render(
      <SlideChart
        chart={chart({
          chart_type: "line",
          data_labels: false,
          series: Array.from({ length: 300 }, (_, index) => ({
            name: `S${index}`,
            values: Array.from({ length: 500 }, () => index),
            color: null,
          })),
        })}
        accents={[]}
      />
    );
    expect(container.querySelectorAll("polyline")).toHaveLength(300);
  });

  test("a chart tells a screen reader its title and values", () => {
    render(<SlideChart chart={chart({ title: "Results" })} accents={[]} />);
    expect(
      screen.getByRole("img", { name: "Results. Profit: Q1 10, Q2 -5, Q3 20" })
    ).toBeInTheDocument();
  });
});

test.each(["column", "bar", "line"] as const)(
  "a %s chart without data labels has values on its axis",
  (chartType) => {
    const ticksOf = (values: number[], dataLabels = false) => {
      const { container, unmount } = render(
        <SlideChart
          chart={chart({
            chart_type: chartType,
            categories: ["A", "B"],
            series: [{ name: "S", values, color: null }],
            data_labels: dataLabels,
          })}
          accents={[]}
        />
      );
      const texts = Array.from(container.querySelectorAll("text"))
        .map((text) => text.textContent ?? "")
        .filter((text) => /^-?[\d.]+$/.test(text));
      unmount();
      return texts;
    };
    expect(ticksOf([10, 20])).toEqual(["0", "5", "10", "15", "20"]);
    expect(ticksOf([1000, 2000])).toEqual(["0", "500", "1000", "1500", "2000"]);
    expect(ticksOf([-0.2, 0.1])).toEqual(["-0.2", "-0.1", "0", "0.1"]);
    // The labels are the values, so the axis has none.
    expect(ticksOf([13, 17], true)).toEqual(["13", "17"]);
  }
);
