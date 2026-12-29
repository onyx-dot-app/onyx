import "@opal/core/interactive/border/styles.css";
import type React from "react";
import { Slot } from "@radix-ui/react-slot";
import { roundingToRem } from "@opal/shared";
import type {
  BorderVariants,
  Rounding,
  StatusColor,
  WithoutStyles,
} from "@opal/types";

/** The colours of a border: each status colour, and the selection colour. */
type BorderColor = StatusColor | "selected";

interface BorderProps extends WithoutStyles<
  Omit<React.HTMLAttributes<HTMLElement>, "children">
> {
  ref?: React.Ref<HTMLElement>;

  /**
   * The line of the border.
   *
   * @default "solid"
   */
  border?: BorderVariants;

  /** The colour of the border. Unset, the child keeps its own colour. */
  borderColor?: BorderColor;

  /** Corner radius, `N / 4` rem. Unset, the child keeps its own radius. */
  rounding?: Rounding;

  /** The one element that gets the border. */
  children: React.ReactElement;
}

/**
 * The attributes that give an element a border. `Border` puts them on its
 * child. A component that picks its own element at run time (a `<div>`, a
 * `<button>` or a link) spreads them on that element.
 */
function borderAttributes(border: BorderVariants, borderColor?: BorderColor) {
  return {
    "data-opal-border": border,
    "data-opal-border-color": borderColor,
  };
}

/**
 * Gives its one child a border. It adds no element: the border attributes
 * merge onto the child, as the `Interactive` parts do. The child must be the
 * element that has the surface, so that the border follows its corners.
 *
 * Other props go on to the child, so an `Interactive` part can have a
 * `Border` as its child.
 */
function Border({
  ref,
  border = "solid",
  borderColor,
  rounding,
  children,
  ...props
}: BorderProps) {
  // SAFETY: a parent that merges its props onto this component can send a
  // style, which the public props leave out.
  const { style: slotStyle, ...rest } = props as typeof props & {
    style?: React.CSSProperties;
  };
  return (
    <Slot
      ref={ref}
      {...rest}
      {...borderAttributes(border, borderColor)}
      style={
        rounding === undefined
          ? slotStyle
          : { borderRadius: roundingToRem(rounding), ...slotStyle }
      }
    >
      {children}
    </Slot>
  );
}

export { Border, borderAttributes, type BorderProps, type BorderColor };
