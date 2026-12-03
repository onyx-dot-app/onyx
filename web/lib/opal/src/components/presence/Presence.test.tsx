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
