import { act, render } from "@tests/setup/test-utils";
import { ResponseCursorScope } from "@/lib/timeline/components/Response";
import { ResponseCursorAnchor } from "@/lib/timeline/components/ResponseCursor";

// jsdom has no layout: a marker sits where its wrapper's data-x/data-y say,
// and the scope's root at the origin.
function mockPositions() {
  jest
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockImplementation(function (this: HTMLElement) {
      const at = this.closest<HTMLElement>("[data-x]");
      return {
        left: Number(at?.dataset.x ?? 0),
        top: Number(at?.dataset.y ?? 0),
        width: 6,
        height: 14,
      } as DOMRect;
    });
}

interface MarkerProps {
  x: number;
  y: number;
  kind?: "slot" | "text";
  /** Text before the marker, as streaming answer text. */
  text?: string;
}

function Marker({ x, y, kind, text = "" }: MarkerProps) {
  return (
    <div data-x={x} data-y={y}>
      {text}
      <ResponseCursorAnchor kind={kind} />
    </div>
  );
}

function cursorOf(container: HTMLElement): HTMLElement {
  return container.querySelector<HTMLElement>(".pointer-events-none")!;
}

function frames(ms: number) {
  act(() => jest.advanceTimersByTime(ms));
}

beforeEach(() => {
  jest.useFakeTimers();
  mockPositions();
  // The test setup reduces motion; the cursor glides only with full motion.
  jest
    .spyOn(window, "matchMedia")
    .mockReturnValue({ matches: false } as MediaQueryList);
});

afterEach(() => {
  jest.restoreAllMocks();
  jest.useRealTimers();
});

test("a cursor that was hidden appears at its marker instead of gliding there", () => {
  const view = render(
    <ResponseCursorScope working>
      <Marker x={10} y={20} />
    </ResponseCursorScope>
  );
  frames(50);
  view.rerender(
    <ResponseCursorScope working hidden>
      <Marker x={10} y={20} />
    </ResponseCursorScope>
  );
  frames(50);
  expect(cursorOf(view.container).style.opacity).toBe("0");

  view.rerender(
    <ResponseCursorScope working>
      <Marker x={300} y={400} />
    </ResponseCursorScope>
  );
  frames(16);
  const cursor = cursorOf(view.container);
  expect(cursor.style.transform).toBe("translate(300px, 400px)");
  expect(cursor.style.opacity).toBe("1");
});

test("a marker that goes away mid-glide leaves the cursor at its place while the turn works", () => {
  const view = render(
    <ResponseCursorScope working>
      <Marker x={0} y={0} kind="slot" />
    </ResponseCursorScope>
  );
  frames(50);
  view.rerender(
    <ResponseCursorScope working>
      <Marker x={200} y={100} kind="text" />
    </ResponseCursorScope>
  );
  frames(32);
  // Mid-glide: the cursor is on its way.
  expect(cursorOf(view.container).style.transform).not.toBe(
    "translate(200px, 100px)"
  );

  view.rerender(<ResponseCursorScope working>{null}</ResponseCursorScope>);
  frames(500);
  const cursor = cursorOf(view.container);
  expect(cursor.style.transform).toBe("translate(200px, 100px)");
  expect(cursor.style.opacity).toBe("1");
});

test("a cursor fades out where it is once the turn ends", () => {
  const view = render(
    <ResponseCursorScope working>
      <Marker x={0} y={0} kind="slot" />
    </ResponseCursorScope>
  );
  frames(50);
  view.rerender(
    <ResponseCursorScope working>
      <Marker x={200} y={100} kind="text" />
    </ResponseCursorScope>
  );
  frames(32);
  view.rerender(<ResponseCursorScope>{null}</ResponseCursorScope>);
  frames(16);
  const cursor = cursorOf(view.container);
  const fadingAt = cursor.style.transform;
  frames(500);
  expect(cursor.style.opacity).toBe("0");
  expect(cursor.style.transform).toBe(fadingAt);
});

test("text that moves the marker moves the cursor before the next frame", async () => {
  const view = render(
    <ResponseCursorScope working>
      <Marker x={10} y={20} text="Light" />
    </ResponseCursorScope>
  );
  frames(50);
  view.rerender(
    <ResponseCursorScope working>
      <Marker x={90} y={20} text="Lighthouses guide" />
    </ResponseCursorScope>
  );
  // Only the mutation callback runs here; no frame passes.
  await act(async () => {});
  expect(cursorOf(view.container).style.transform).toBe(
    "translate(90px, 20px)"
  );
});
