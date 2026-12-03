import { fireEvent, render } from "@tests/setup/test-utils";
import { Presence } from "@opal/components";

afterEach(() => jest.restoreAllMocks());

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

    fireEvent(motion!, new Event("animationcancel"));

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

  fireEvent(motion!, new Event("animationcancel"));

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
  fireEvent(motion!, new Event("animationcancel"));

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
