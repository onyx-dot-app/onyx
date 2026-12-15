import { fitView } from "@/lib/answerText/mermaidViewer";

const BOX = { width: 1200, height: 600 };

test("a diagram that fits shows at full size or larger, centred", () => {
  const view = fitView(BOX, { width: 300, height: 200 }, 1);
  expect(view.scale).toBeGreaterThanOrEqual(1);
  expect(view.x).toBe((BOX.width - 300 * view.scale) / 2);
  expect(view.y).toBe((BOX.height - 200 * view.scale) / 2);
});

test("a tall diagram uses the whole height", () => {
  const view = fitView(BOX, { width: 400, height: 1100 }, 0.5);
  expect(1100 * view.scale).toBeCloseTo(BOX.height - 48);
});

test("the large view is never smaller than the diagram was inline", () => {
  expect(fitView(BOX, { width: 400, height: 1100 }, 0.75).scale).toBe(0.75);
});

test("a small diagram grows only up to twice its size", () => {
  expect(fitView(BOX, { width: 50, height: 20 }, 1).scale).toBe(2);
});
