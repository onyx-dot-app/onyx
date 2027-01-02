import { fireEvent, render } from "@tests/setup/test-utils";
import { Presence } from "@opal/components";

afterEach(() => jest.restoreAllMocks());

// jsdom has no AnimationEvent constructor.
function animationCancel(animationName: string): Event {
  return Object.assign(new Event("animationcancel"), { animationName });
}

test.each([false, true])(
  "a cancelled entry animation finishes the entry (grow=%s)",
  (grow) => {
    const { container } = render(
      <Presence grow={grow}>
        <span>Content</span>
      </Presence>
    );
    const motion = container.querySelector<HTMLElement>(
      ".opal-presence-motion"
    );
    expect(motion?.dataset.presencePhase).toBe("entering");

    fireEvent(motion!, animationCancel("opal-presence-in"));

    expect(motion?.dataset.presencePhase).toBe("shown");
  }
);

test("a phase change that cancels the running animation still plays the next one", () => {
  // SAFETY: Presence reads only `matches`.
  jest
    .spyOn(window, "matchMedia")
    .mockReturnValue({ matches: false } as MediaQueryList);
  const { container, rerender } = render(
    <Presence show>
      <span>Content</span>
    </Presence>
  );
  rerender(
    <Presence show={false}>
      <span>Content</span>
    </Presence>
  );
  const motion = container.querySelector<HTMLElement>(".opal-presence-motion");
  expect(motion?.dataset.presencePhase).toBe("leaving");

  fireEvent(motion!, animationCancel("opal-presence-in"));

  expect(
    container.querySelector<HTMLElement>(".opal-presence-motion")?.dataset
      .presencePhase
  ).toBe("leaving");
});

test("reduced motion turned on during a grow exit finishes the exit with no collapse", () => {
  // SAFETY: Presence reads only `matches`.
  jest
    .spyOn(window, "matchMedia")
    .mockReturnValue({ matches: false } as MediaQueryList);
  const onExited = jest.fn();
  const { container, rerender } = render(
    <Presence show grow onExited={onExited}>
      <span>Content</span>
    </Presence>
  );
  rerender(
    <Presence show={false} grow onExited={onExited}>
      <span>Content</span>
    </Presence>
  );
  const motion = container.querySelector<HTMLElement>(".opal-presence-motion");
  expect(motion?.dataset.presencePhase).toBe("leaving");

  // SAFETY: Presence reads only `matches`.
  jest
    .spyOn(window, "matchMedia")
    .mockReturnValue({ matches: true } as MediaQueryList);
  fireEvent(motion!, animationCancel("opal-presence-out"));

  expect(onExited).toHaveBeenCalledTimes(1);
  expect(container).toBeEmptyDOMElement();
});

test("a cancelled exit animation finishes the exit without reduced motion", () => {
  // SAFETY: Presence reads only `matches`.
  jest
    .spyOn(window, "matchMedia")
    .mockReturnValue({ matches: false } as MediaQueryList);
  const onExited = jest.fn();
  const { container, rerender } = render(
    <Presence show onExited={onExited}>
      <span>Content</span>
    </Presence>
  );
  rerender(
    <Presence show={false} onExited={onExited}>
      <span>Content</span>
    </Presence>
  );
  const motion = container.querySelector<HTMLElement>(".opal-presence-motion");
  expect(motion?.dataset.presencePhase).toBe("leaving");

  fireEvent(motion!, animationCancel("opal-presence-out"));

  expect(onExited).toHaveBeenCalledTimes(1);
  expect(container).toBeEmptyDOMElement();
});

test("a callback ref's cleanup runs on unmount", () => {
  const cleanup = jest.fn();
  const ref = jest.fn((_node: HTMLDivElement | null) => cleanup);
  const { unmount } = render(
    <Presence ref={ref}>
      <span>Content</span>
    </Presence>
  );

  unmount();

  expect(cleanup).toHaveBeenCalledTimes(1);
  expect(ref).not.toHaveBeenCalledWith(null);
});

test("a delay sets the entry's delay variable in milliseconds", () => {
  const { container } = render(
    <Presence delay={120}>
      <span>Content</span>
    </Presence>
  );
  const root = container.querySelector<HTMLElement>(".opal-presence");
  expect(root?.style.getPropertyValue("--opal-presence-delay")).toBe("120ms");
});
