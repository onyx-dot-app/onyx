import { render } from "@tests/setup/test-utils";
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
});
