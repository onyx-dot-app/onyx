import { act, renderHook } from "@tests/setup/test-utils";
import { useContextMenuAnchor } from "@opal/hooks";

describe("useContextMenuAnchor", () => {
  it("anchors at the right-click until cleared", () => {
    const { result } = renderHook(() => useContextMenuAnchor());
    expect(result.current.virtualAnchor).toBeUndefined();
    const preventDefault = jest.fn();
    act(() =>
      result.current.openAt({ clientX: 12, clientY: 34, preventDefault })
    );
    expect(preventDefault).toHaveBeenCalled();
    const rect = result.current.virtualAnchor?.getBoundingClientRect();
    expect([rect?.x, rect?.y, rect?.width]).toEqual([12, 34, 0]);
    act(() => result.current.clear());
    expect(result.current.virtualAnchor).toBeUndefined();
  });
});
