import { act, renderHook } from "@tests/setup/test-utils";
import useScreenSize from "@opal/hooks/useScreenSize";
import { MEDIUM_BREAKPOINT_PX } from "@opal/constants";

it("shares resize notifications until the last consumer unmounts", () => {
  const width = window.innerWidth;
  const added = jest.spyOn(window, "addEventListener");
  const removed = jest.spyOn(window, "removeEventListener");
  try {
    const first = renderHook(useScreenSize);
    const second = renderHook(useScreenSize);
    const resizeListeners = added.mock.calls.filter(
      ([type]) => type === "resize"
    );
    expect(resizeListeners).toHaveLength(1);
    act(() => {
      window.innerWidth = MEDIUM_BREAKPOINT_PX - 1;
      window.dispatchEvent(new Event("resize"));
    });
    expect(first.result.current.isSmallScreen).toBe(true);
    expect(second.result.current.width).toBe(MEDIUM_BREAKPOINT_PX - 1);
    first.unmount();
    expect(removed).not.toHaveBeenCalledWith("resize", resizeListeners[0]![1]);
    act(() => {
      window.innerWidth = MEDIUM_BREAKPOINT_PX;
      window.dispatchEvent(new Event("resize"));
    });
    expect(second.result.current.isSmallScreen).toBe(false);
    second.unmount();
    expect(removed).toHaveBeenCalledWith("resize", resizeListeners[0]![1]);
  } finally {
    window.innerWidth = width;
    added.mockRestore();
    removed.mockRestore();
  }
});
