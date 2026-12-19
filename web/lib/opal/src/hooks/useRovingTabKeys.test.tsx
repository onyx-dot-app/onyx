import { renderHook } from "@testing-library/react";
import useRovingTabKeys from "@opal/hooks/useRovingTabKeys";

it("steps with the arrows and goes to the ends with Home and End", () => {
  const { result } = renderHook(() => useRovingTabKeys({ direction: "ltr" }));
  const { targetOf } = result.current;
  expect(targetOf("ArrowRight", 1, 3)).toBe(2);
  expect(targetOf("ArrowLeft", 1, 3)).toBe(0);
  expect(targetOf("Home", 2, 3)).toBe(0);
  expect(targetOf("End", 0, 3)).toBe(2);
  expect(targetOf("ArrowRight", 2, 3)).toBeNull();
  expect(targetOf("Enter", 1, 3)).toBeNull();
});

it("goes the way the arrow points in right-to-left", () => {
  const { result } = renderHook(() => useRovingTabKeys({ direction: "rtl" }));
  expect(result.current.stepOf("ArrowLeft")).toBe(1);
  expect(result.current.targetOf("ArrowLeft", 0, 3)).toBe(1);
  expect(result.current.targetOf("ArrowRight", 0, 3)).toBeNull();
});

it("goes around the ends when it wraps", () => {
  const { result } = renderHook(() =>
    useRovingTabKeys({ direction: "ltr", wrap: true })
  );
  expect(result.current.targetOf("ArrowRight", 2, 3)).toBe(0);
  expect(result.current.targetOf("ArrowLeft", 0, 3)).toBe(2);
});
