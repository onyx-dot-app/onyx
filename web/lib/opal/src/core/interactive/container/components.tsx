import { NavLink } from "@opal/navigation/components";
import type { Route } from "next";
import "@opal/core/interactive/shared.css";
import React from "react";
import { cn } from "@opal/utils";
import type {
  BorderVariants,
  ButtonType,
  Rounding,
  WithoutStyles,
} from "@opal/types";
import {
  borderAttributes,
  type BorderColor,
} from "@opal/core/interactive/border/components";
import {
  containerSizeVariants,
  roundingToRem,
  spacingToRem,
  type ContainerSizeVariants,
  type OverridableExtremaSizeVariants,
  widthVariants,
} from "@opal/shared";

/**
 * Props for {@link InteractiveContainer}.
 *
 * Extends standard `<div>` attributes (minus `className` and `style`).
 */
interface InteractiveContainerProps extends WithoutStyles<
  React.HTMLAttributes<HTMLDivElement>
> {
  /**
   * Ref forwarded to the underlying element.
   */
  ref?: React.Ref<HTMLElement>;

  /**
   * HTML button type (e.g. `"submit"`, `"button"`, `"reset"`).
   *
   * When provided, renders a `<button>` element instead of a `<div>`.
   * This keeps all styling (background, rounding, height) on a single
   * element — unlike a wrapper approach which would split them.
   *
   * Mutually exclusive with `href`.
   */
  type?: ButtonType;

  form?: string;

  /**
   * The line of the container's border.
   *
   * @default "none"
   */
  border?: BorderVariants;

  /** The colour of the border. Unset, the surface gives the colour. */
  borderColor?: BorderColor;

  /**
   * Corner radius, on the same scale as `Spacing`: `N` is `N / 4` rem, so
   * `rounding={2}` is the same distance as `padding={2}`. `"full"` is a pill.
   *
   * @default 3
   */
  rounding?: Rounding;

  /**
   * Size preset controlling the container's height, min-width, and padding.
   *
   * @default "lg"
   */
  size?: ContainerSizeVariants;

  /**
   * The container's horizontal size: `"fit"`, `"full"`, or a fixed length as
   * a spacing step (`N / 4` rem).
   *
   * @default "fit"
   */
  width?: OverridableExtremaSizeVariants;

  /**
   * Where the content sits along the row, e.g. `"start"` for a full-width
   * button whose label leads from the start edge.
   *
   * @default "center"
   */
  justifyContent?: "center" | "start";
}

/**
 * Structural container for use inside `Interactive.Stateless` or
 * `Interactive.Stateful`.
 *
 * Provides a `<div>` with design-system-controlled border, padding, rounding,
 * and height. When nested under a Radix Slot-based parent, correctly extracts
 * and merges injected `className` and `style` values.
 */
function InteractiveContainer({
  ref,
  type,
  form,
  border = "none",
  borderColor,
  rounding = 3,
  size = "lg",
  width = "fit",
  justifyContent = "center",
  ...props
}: InteractiveContainerProps) {
  const {
    className: slotClassName,
    style: slotStyle,
    href,
    target,
    rel,
    download,
    ...rest
  } = props as typeof props & {
    className?: string;
    style?: React.CSSProperties;
    href?: string;
    target?: string;
    rel?: string;
    download?: string | true;
  };
  const { height, minWidth, padding } = containerSizeVariants[size];
  const sharedProps = {
    ...rest,
    className: cn(
      "interactive-container",
      height,
      minWidth,
      padding,
      typeof width === "number" ? "shrink-0" : widthVariants[width],
      slotClassName
    ),
    ...(border !== "none" && borderAttributes(border, borderColor)),
    // Radius is written straight in rather than looked up as a class, so the
    // step can come from a runtime value. A Slot-injected radius still wins.
    style: {
      borderRadius: roundingToRem(rounding),
      ...(typeof width === "number" && { width: spacingToRem(width) }),
      ...(justifyContent === "start" && { justifyContent: "flex-start" }),
      ...slotStyle,
    },
  };

  // A download is a file, not a page: the router must not prefetch or render it.
  if (href && download !== undefined) {
    // SAFETY: this branch renders an anchor, so the ref targets one.
    const anchorRef = ref as React.Ref<HTMLAnchorElement>;
    // SAFETY: the shared DOM props hold no div-only attribute.
    const anchorProps = sharedProps as React.HTMLAttributes<HTMLAnchorElement>;
    return (
      <a
        ref={anchorRef}
        href={href}
        download={download}
        target={target}
        rel={rel}
        {...anchorProps}
      >
        {rest.children}
      </a>
    );
  }

  if (href) {
    return (
      <NavLink
        ref={ref as React.Ref<HTMLAnchorElement>}
        href={href as Route}
        target={target}
        rel={rel}
        {...(sharedProps as React.HTMLAttributes<HTMLAnchorElement>)}
      />
    );
  }

  if (type) {
    const ariaDisabled = (rest as Record<string, unknown>)["aria-disabled"];
    const nativeDisabled =
      ariaDisabled === true || ariaDisabled === "true" || undefined;
    return (
      <button
        ref={ref as React.Ref<HTMLButtonElement>}
        type={type}
        form={form}
        disabled={nativeDisabled}
        {...(sharedProps as React.HTMLAttributes<HTMLButtonElement>)}
      />
    );
  }
  return <div ref={ref as React.Ref<HTMLDivElement>} {...sharedProps} />;
}

export { InteractiveContainer, type InteractiveContainerProps };
