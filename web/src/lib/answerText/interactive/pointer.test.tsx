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

const drag = (handle: HTMLElement, clientX: number, clientY = 0) => {
  fireEvent.pointerDown(handle, { pointerId: 9, button: 0, isPrimary: true });
  fireEvent.pointerUp(handle, { pointerId: 9, clientX, clientY });
};

test("a handle with an inverse scale follows the arrow keys", async () => {
  show(`<card title="Level">
{@body const [n,setN]=DIL.useState(50)}
<svg viewBox="0 0 600 280"><circle label="Level" cx={10} cy={100-n} r={8} dragY={setN} minY={0} maxY={100}/></svg>
<text>{n} up</text>
</card>`);
  const handle = await screen.findByRole("slider", { name: "Level" });
  fireEvent.keyDown(handle, { key: "ArrowUp" });
  expect(screen.getByText("51 up")).toBeVisible();
});

test("a whole-number handle moves by whole numbers", async () => {
  show(`<card title="Plan">
{@body const [n,setN]=DIL.useState(1)}
<svg viewBox="0 0 600 280"><circle label="Plan" cx={100*n} cy={9} r={8} dragX={setN} minX={0} maxX={200}/></svg>
<text>{["Basic","Pro","Max"][n]}</text>
</card>`);
  const handle = await screen.findByRole("slider", { name: "Plan" });
  fireEvent.keyDown(handle, { key: "ArrowRight" });
  expect(screen.getByText("Max")).toBeVisible();
});

test("a handle on a small range keeps the digits of the range", async () => {
  show(`<card title="Rate">
{@body const [n,setN]=DIL.useState(0.0015)}
<svg viewBox="0 0 600 280"><circle label="Rate" cx={100000*n} cy={9} r={8} dragX={setN} minX={100} maxX={200}/></svg>
<text>{n} rate</text>
</card>`);
  drag(await screen.findByRole("slider", { name: "Rate" }), 120);
  expect(screen.getByText("0.0012 rate")).toBeVisible();
});

test("a shape's pointer position is inside its transform, a group's is not", async () => {
  const matrix = jest
    .spyOn(SVGElement.prototype as SVGGraphicsElement, "getScreenCTM")
    .mockClear();
  show(`<card title="Moves">
{@body const [a,setA]=DIL.useState(50)}
{@body const [b,setB]=DIL.useState(50)}
<svg viewBox="0 0 600 280">
<circle label="Shape" cx={a} cy={9} r={8} transform="translate(20,0)" dragX={setA} minX={0} maxX={100}/>
<g label="Group" transform={"translate("+b+",0)"} dragX={setB} minX={0} maxX={100}><rect width={5} height={5}/></g>
</svg>
</card>`);
  const shape = await screen.findByRole("slider", { name: "Shape" });
  drag(shape, 60);
  expect(matrix.mock.contexts.at(-1)).toBe(shape);
  const group = screen.getByRole("slider", { name: "Group" });
  drag(group, 60);
  expect(matrix.mock.contexts.at(-1)).toBe(group.parentElement);
  matrix.mockRestore();
});

test("a click on nested shapes keeps the changes of both", async () => {
  show(`<card title="Nested">
{@body const [a,setA]=DIL.useState(0)}
{@body const [b,setB]=DIL.useState(0)}
<svg viewBox="0 0 600 280"><g label="Outer" onClick={()=>setA(1)}><rect label="Inner" width={9} height={9} onClick={()=>setB(2)}/></g></svg>
<text>{a}-{b}</text>
</card>`);
  fireEvent.click(await screen.findByRole("button", { name: "Inner" }));
  expect(screen.getByText("1-2")).toBeVisible();
});

test("a click shows its choice while the pointer stays on the shape", async () => {
  show(`<card title="Pick">
{@body const [n,setN]=DIL.useState(0)}
<svg viewBox="0 0 600 280"><rect label="Bar" width={9} height={9} onHover={()=>setN(1)} onClick={()=>setN(2)}/></svg>
<text>choice {n}</text>
</card>`);
  const bar = await screen.findByRole("button", { name: "Bar" });
  fireEvent.focus(bar);
  expect(screen.getByText("choice 1")).toBeVisible();
  fireEvent.click(bar);
  expect(screen.getByText("choice 2")).toBeVisible();
});
