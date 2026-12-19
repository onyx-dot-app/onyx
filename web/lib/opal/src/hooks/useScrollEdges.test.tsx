import { useRef } from "react";
import { act, fireEvent, render } from "@tests/setup/test-utils";
import { scrollEdgeFadeClass, useScrollEdges } from "@opal/hooks";
import type { UseScrollEdgesOptions } from "@opal/hooks/useScrollEdges";

function setSize(element: HTMLElement, scrollWidth: number, width: number) {
  Object.defineProperty(element, "scrollWidth", { value: scrollWidth });
  Object.defineProperty(element, "clientWidth", { value: width });
}

function Strip(props: UseScrollEdgesOptions) {
  const ref = useRef<HTMLDivElement>(null);
  const { edges, update } = useScrollEdges(ref, props);
  return (
    <div
      ref={ref}
      data-testid="strip"
      data-start={String(edges.start)}
      data-end={String(edges.end)}
      onScroll={update}
    />
  );
}

function scrollTo(strip: HTMLElement, left: number) {
  act(() => {
    strip.scrollLeft = left;
    fireEvent.scroll(strip);
  });
}

describe("useScrollEdges", () => {
  it("reports the hidden edges of an LTR scroller", () => {
    const { getByTestId } = render(<Strip />);
    const strip = getByTestId("strip");
    setSize(strip, 300, 100);
    scrollTo(strip, 0);
    expect(strip.dataset).toMatchObject({ start: "false", end: "true" });
    scrollTo(strip, 100);
    expect(strip.dataset).toMatchObject({ start: "true", end: "true" });
    scrollTo(strip, 200);
    expect(strip.dataset).toMatchObject({ start: "true", end: "false" });
  });

  it("swaps the edges for RTL content in an LTR scroller", () => {
    const { getByTestId } = render(<Strip direction="rtl" />);
    const strip = getByTestId("strip");
    setSize(strip, 300, 100);
    scrollTo(strip, 0);
    expect(strip.dataset).toMatchObject({ start: "true", end: "false" });
  });

  it("fades only the hidden edges", () => {
    expect(scrollEdgeFadeClass({ start: false, end: false })).toBeUndefined();
    expect(scrollEdgeFadeClass({ start: true, end: false })).toContain(
      "rtl:[mask-image:linear-gradient(to_left"
    );
  });
});
