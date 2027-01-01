import type { KeyboardEvent, PointerEvent } from "react";
import type { Changes, DragAxis } from "@onyx-ai/dil/events";
import type { Scalar } from "@onyx-ai/dil/expressions";
import type { View } from "@onyx-ai/dil/dilRuntime";

// A value on the handle's range, without digits that the range cannot show.
function snap(axis: DragAxis, n: number) {
  const digits = 3 - Math.floor(Math.log10(axis.max - axis.min));
  const factor = axis.whole ? 1 : 10 ** Math.max(2, digits);
  return Math.max(
    axis.min,
    Math.min(axis.max, Math.round(n * factor) / factor)
  );
}

export function drawingEvents(
  v: View,
  name: string,
  commit: (changes: Changes) => void,
  preview: (changes: Changes | null) => void,
  /** `v` is older than `current` while a computation is `pending`. */
  {
    pending,
    current,
  }: { pending: boolean; current: ReadonlyMap<string, Scalar> }
) {
  const { click, hover, drag } = v;
  if (!click && !hover && !drag) return {};
  const axis = drag?.x ?? drag?.y;
  const activate = () => {
    if (!pending) commit([...(hover ?? []), ...(click ?? [])]);
  };
  const show = () => {
    if (!pending && hover) preview(hover);
  };
  const move = (event: PointerEvent<SVGGraphicsElement>) => {
    if (!drag || !event.currentTarget.hasPointerCapture(event.pointerId))
      return;
    // A shape's coordinate is inside its own transform. A group has none, so
    // its transform is its place in the parent.
    const own = ["cx", "cy", "x", "y"].some((k) => v.props.has(k));
    const space = own
      ? event.currentTarget
      : event.currentTarget.parentElement?.closest<SVGGraphicsElement>("svg,g");
    const matrix = space?.getScreenCTM();
    if (!matrix) return;
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(
      matrix.inverse()
    );
    const changes: Changes = [];
    for (const key of ["x", "y"] as const) {
      const a = drag[key];
      if (!a || !Number.isFinite(point[key])) continue;
      changes.push([a.id, snap(a, (point[key] - a.offset) / a.scale)]);
    }
    if (changes.length) commit(changes);
  };
  return {
    tabIndex: 0,
    "aria-label": name,
    ...(hover && {
      onPointerEnter: show,
      onPointerLeave: () => preview(null),
      onFocus: show,
      onBlur: () => preview(null),
    }),
    ...(drag && axis
      ? {
          role: "slider",
          "aria-valuemin": axis.min,
          "aria-valuemax": axis.max,
          "aria-valuenow": axis.value,
          "aria-orientation": drag.x ? "horizontal" : "vertical",
          onPointerDown: (event: PointerEvent<SVGGraphicsElement>) => {
            if (!event.isPrimary || event.button !== 0) return;
            event.currentTarget.setPointerCapture(event.pointerId);
            event.stopPropagation();
          },
          onPointerMove: move,
          onPointerUp: move,
        }
      : { role: "button", onClick: activate }),
    onKeyDown: (event: KeyboardEvent<SVGGraphicsElement>) => {
      const key = event.key;
      if (axis && drag) {
        if (
          ![
            "ArrowLeft",
            "ArrowRight",
            "ArrowUp",
            "ArrowDown",
            "Home",
            "End",
          ].includes(key)
        )
          return;
        const a =
          (key === "ArrowUp" || key === "ArrowDown" ? drag.y : drag.x) ?? axis;
        const direction = key === "ArrowRight" || key === "ArrowUp" ? 1 : -1;
        const step = (a.max - a.min) / 100;
        const delta =
          direction *
          (a === drag.y ? -1 : 1) *
          Math.sign(a.scale) *
          (a.whole ? Math.max(1, Math.round(step)) : step) *
          (event.shiftKey ? 10 : 1);
        event.preventDefault();
        commit([
          [
            a.id,
            key === "Home"
              ? a.min
              : key === "End"
                ? a.max
                : snap(a, Number(current.get(a.id) ?? a.value) + delta),
          ],
        ]);
      } else if (key === "Enter" || key === " ") {
        event.preventDefault();
        activate();
      }
    },
  };
}
