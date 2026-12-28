import type { KeyboardEvent, PointerEvent } from "react";
import type { Changes, DragAxis } from "@onyx-ai/dil/events";
import type { View } from "@onyx-ai/dil/dilRuntime";

function clamp(axis: DragAxis, n: number) {
  return Math.max(axis.min, Math.min(axis.max, n));
}

export function drawingEvents(
  v: View,
  name: string,
  commit: (changes: Changes) => void,
  preview: (changes: Changes | null) => void
) {
  const { click, hover, drag } = v;
  if (!click && !hover && !drag) return {};
  const axis = drag?.x ?? drag?.y;
  const activate = () => commit([...(hover ?? []), ...(click ?? [])]);
  const move = (event: PointerEvent<SVGGraphicsElement>) => {
    if (!drag || !event.currentTarget.hasPointerCapture(event.pointerId))
      return;
    const matrix = event.currentTarget.parentElement
      ?.closest<SVGGraphicsElement>("svg,g")
      ?.getScreenCTM();
    if (!matrix) return;
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(
      matrix.inverse()
    );
    const changes: Changes = [];
    for (const key of ["x", "y"] as const) {
      const a = drag[key];
      if (!a || !Number.isFinite(point[key])) continue;
      const value = (point[key] - a.offset) / a.scale;
      const factor = a.whole ? 1 : 100;
      changes.push([a.id, clamp(a, Math.round(value * factor) / factor)]);
    }
    if (changes.length) commit(changes);
  };
  return {
    tabIndex: 0,
    "aria-label": name,
    ...(hover && {
      onPointerEnter: () => preview(hover),
      onPointerLeave: () => preview(null),
      onFocus: () => preview(hover),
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
        const delta =
          ((direction * (a === drag.y ? -1 : 1) * (a.max - a.min)) / 100) *
          (event.shiftKey ? 10 : 1);
        event.preventDefault();
        commit([
          [
            a.id,
            key === "Home"
              ? a.min
              : key === "End"
                ? a.max
                : clamp(a, a.value + delta),
          ],
        ]);
      } else if (key === "Enter" || key === " ") {
        event.preventDefault();
        activate();
      }
    },
  };
}
