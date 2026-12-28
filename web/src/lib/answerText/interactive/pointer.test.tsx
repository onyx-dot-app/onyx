import { fireEvent, render, screen } from "@tests/setup/test-utils";
import { AnswerMarkdown } from "../components";

// jsdom has no pointer events, pointer capture or SVG geometry. Use an identity screen matrix,
// so that a client position is the same position in the drawing.
const capture = new Set<number>();
beforeAll(() => {
  Object.assign(Element.prototype, {
    setPointerCapture: (id: number) => capture.add(id),
    hasPointerCapture: (id: number) => capture.has(id),
  });
  Object.assign(SVGElement.prototype, {
    getScreenCTM: () => ({ inverse: () => ({}) }),
  });
  class PointerEvent extends MouseEvent {
    pointerId: number;
    isPrimary: boolean;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 1;
      this.isPrimary = init.isPrimary ?? true;
    }
  }
  Object.assign(globalThis, {
    PointerEvent,
    DOMPoint: class {
      constructor(
        public x: number,
        public y: number
      ) {}
      matrixTransform() {
        return this;
      }
    },
  });
});
afterEach(() => capture.clear());

const show = (dil: string) =>
  render(<AnswerMarkdown content={"~~~dil\n" + dil + "\n~~~"} />);

test("dragging a handle maps the pointer through its formula to the value", async () => {
  show(`<card title="Seats">
{@body const [n,setN]=DIL.useState(10)}
<svg viewBox="0 0 600 280"><circle label="Seats" cx={50 + n*12.5} cy={140} r={8} dragX={setN} minX={50} maxX={550}/></svg>
<text>{n} seats</text>
</card>`);
  const handle = await screen.findByRole("slider", { name: "Seats" });
  fireEvent.pointerMove(handle, { pointerId: 1, clientX: 150, clientY: 0 });
  expect(screen.getByText("10 seats")).toBeVisible();
  fireEvent.pointerDown(handle, { pointerId: 1, button: 0, isPrimary: true });
  fireEvent.pointerMove(handle, { pointerId: 1, clientX: 150, clientY: 0 });
  expect(screen.getByText("8 seats")).toBeVisible();
  fireEvent.pointerUp(handle, { pointerId: 1, clientX: 9999, clientY: 0 });
  expect(screen.getByText("40 seats")).toBeVisible();
});

test("a secondary button does not start a drag", async () => {
  show(`<card title="Seats">
{@body const [n,setN]=DIL.useState(10)}
<svg viewBox="0 0 600 280"><circle label="Seats" cx={50 + n*12.5} cy={140} r={8} dragX={setN} minX={50} maxX={550}/></svg>
<text>{n} seats</text>
</card>`);
  const handle = await screen.findByRole("slider", { name: "Seats" });
  fireEvent.pointerDown(handle, { pointerId: 2, button: 2, isPrimary: true });
  fireEvent.pointerMove(handle, { pointerId: 2, clientX: 150, clientY: 0 });
  expect(screen.getByText("10 seats")).toBeVisible();
});

test("a vertical handle moves with the arrow keys and focus previews a hover", async () => {
  show(`<card title="Level">
{@body const [y,setY]=DIL.useState(50)}
{@body const [tip,setTip]=DIL.useState(0)}
<svg viewBox="0 0 600 280">
<circle label="Level" cx={300} cy={y} r={8} dragY={setY} minY={0} maxY={100}/>
<g label="Hint" onHover={()=>setTip(1)}><rect width={20} height={20}/></g>
</svg>
<text>{y} / {tip}</text>
</card>`);
  const handle = await screen.findByRole("slider", { name: "Level" });
  expect(handle).toHaveAttribute("aria-orientation", "vertical");
  fireEvent.keyDown(handle, { key: "ArrowUp" });
  expect(screen.getByText("49 / 0")).toBeVisible();
  fireEvent.keyDown(handle, { key: "ArrowDown", shiftKey: true });
  expect(screen.getByText("59 / 0")).toBeVisible();
  fireEvent.keyDown(handle, { key: "Home" });
  expect(screen.getByText("0 / 0")).toBeVisible();
  fireEvent.keyDown(handle, { key: "a" });
  const hint = screen.getByRole("button", { name: "Hint" });
  fireEvent.focus(hint);
  expect(screen.getByText("0 / 1")).toBeVisible();
  fireEvent.blur(hint);
  expect(screen.getByText("0 / 0")).toBeVisible();
  fireEvent.keyDown(hint, { key: " " });
  expect(screen.getByText("0 / 1")).toBeVisible();
});

test("dragging across a chart zooms to the selected periods", async () => {
  const { container } = show(
    `<card title="Orders"><chart labels={["Jan","Feb","Mar","Apr"]}><series type="line" name="Orders" data={[4,6,8,7]}/></chart></card>`
  );
  const plot = await screen.findByRole("slider");
  fireEvent.pointerDown(plot, { pointerId: 3, clientX: 0 });
  fireEvent.pointerMove(plot, { pointerId: 3, clientX: 300 });
  fireEvent.pointerUp(plot, { pointerId: 3, clientX: 300 });
  expect(screen.getByRole("button", { name: "Reset zoom" })).toBeVisible();
  expect(container.querySelectorAll("svg circle").length).toBeLessThan(4);
  fireEvent.pointerDown(plot, { pointerId: 4, clientX: 0 });
  fireEvent.pointerCancel(plot, { pointerId: 4 });
  fireEvent.pointerLeave(plot);
  fireEvent.click(screen.getByRole("button", { name: "Reset zoom" }));
  expect(screen.queryByRole("button", { name: "Reset zoom" })).toBeNull();
});
