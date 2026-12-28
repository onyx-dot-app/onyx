import "@opal/core/interactive/shared.css";
import "@opal/core/interactive/stateful/styles.css";
import React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cn } from "@opal/utils";
import { guardPortalClick } from "@opal/core/interactive/utils";
import type { ButtonType, WithoutStyles } from "@opal/types";
import { useAncestorDims } from "@opal/core/disabled/context";

type InteractiveStatefulVariant =
  | "select-light"
  | "select-heavy"
  | "select-card"
  | "select-input"
  | "select-filter"
  | "sidebar-heavy"
  | "sidebar-light";
type InteractiveStatefulProminence = "primary" | "secondary" | "tertiary";
type InteractiveStatefulState = "empty" | "filled" | "selected";
type InteractiveStatefulInteraction = "rest" | "hover" | "active";

/**
 * Props for {@link InteractiveStateful}.
 */
interface InteractiveStatefulProps extends WithoutStyles<
  React.HTMLAttributes<HTMLElement>
> {
  ref?: React.Ref<HTMLElement>;

  /**
   * Visual variant controlling the color palette and behavior.
   *
   * - `"select-light"` — transparent selected background (for inline toggles)
   * - `"select-heavy"` — tinted selected background (for list rows, model pickers)
   * - `"select-card"` — like select-heavy but filled state has a visible background (for cards/larger surfaces)
   * - `"select-input"` — rests at neutral-00 (matches input bar), hover/active shows neutral-03
   * - `"select-filter"` — empty/filled rest on tint-01; selected state uses inverted tint backgrounds and inverted text (for filter buttons)
   * - `"sidebar-heavy"` — sidebar navigation items: muted when unselected (text-03/text-02), bold when selected (text-04/text-03)
   * - `"sidebar-light"` — sidebar navigation items: uniformly muted across all states (text-02/text-02)
   *
   * @default "select-heavy"
   */
  variant?: InteractiveStatefulVariant;

  /**
   * Surface intensity at rest. Only the `select-heavy` family defines
   * prominence cells; other variants have a single look and ignore it.
   *
   * - `"primary"` — rests on `background-tint-00`
   * - `"secondary"` — rests on `background-tint-01`
   * - `"tertiary"` — transparent at rest
   *
   * Prominence affects only the at-rest empty/filled backgrounds: hover,
   * active, selected and disabled cells stay the variant's own.
   *
   * @default "tertiary"
   */
  prominence?: InteractiveStatefulProminence;

  /**
   * The current value state of this element.
   *
   * - `"empty"` — no value / unset
   * - `"filled"` — has a value but not actively selected
   * - `"selected"` — actively chosen / focused
   *
   * @default "empty"
   */
  state?: InteractiveStatefulState;

  /**
   * JS-controllable interaction state override.
   *
   * - `"rest"` — default appearance (no override)
   * - `"hover"` — forces hover visual state
   * - `"active"` — forces active/pressed visual state
   *
   * @default "rest"
   */
  interaction?: InteractiveStatefulInteraction;

  /**
   * Tailwind group class (e.g. `"group/Card"`) for `group-hover:*` utilities.
   */
  group?: string;

  /**
   * HTML button type. When set to `"submit"`, `"button"`, or `"reset"`, the
   * element is treated as inherently interactive for cursor styling purposes
   * even without an explicit `onClick` or `href`.
   */
  type?: ButtonType;

  /**
   * URL to navigate to when clicked. Passed through Slot to the child.
   */
  href?: string;

  /**
   * Link target (e.g. `"_blank"`). Only used when `href` is provided.
   */
  target?: string;

  /**
   * Keeps the resting colours but drops the hover, focus and pressed states.
   * Children stay fully interactive, unlike the HTML `inert` attribute.
   *
   * Without a value, a surface with no `onClick`, `href` or `type` is
   * passive. Pass `true` for a surface that is not clickable right now (e.g.
   * an open card that a click only folds while closed). Pass `false` when
   * another control owns the click and drives this surface (e.g. a row in a
   * menu).
   */
  passive?: boolean;

  /**
   * Applies variant-specific disabled colors and suppresses clicks.
   */
  disabled?: boolean;
}

/**
 * Stateful interactive surface primitive.
 *
 * The foundational building block for elements that maintain a value state
 * (empty/filled/selected). Applies variant/state color styling via CSS
 * data-attributes and merges onto a single child element via Radix `Slot`.
 *
 * Disabled state is controlled via the `disabled` prop.
 */
function InteractiveStateful({
  ref,
  variant = "select-heavy",
  prominence = "tertiary",
  state = "empty",
  interaction = "rest",
  group,
  type,
  href,
  target,
  disabled,
  passive,
  ...props
}: InteractiveStatefulProps) {
  const ancestorDims = useAncestorDims();
  const isDisabled = !!disabled;

  // onClick/href are always passed directly — Stateful is the outermost Slot,
  // so Radix Slot-injected handlers don't bypass this guard.
  // A surface that reacts to hover is a surface that a click acts on. With
  // no action it is passive, unless the caller says that its owner acts.
  const isPassive =
    passive ??
    (!props.onClick &&
      !props.onPointerDown &&
      !props.onMouseDown &&
      !href &&
      !type);
  const classes = cn(
    "interactive",
    isPassive && "cursor-default! select-auto!",
    group
  );

  const dataAttrs = {
    "data-interactive-variant": variant,
    "data-interactive-prominence": prominence,
    "data-interactive-state": state,
    "data-passive": isPassive ? "true" : undefined,
    "data-interaction": interaction !== "rest" ? interaction : undefined,
    "data-disabled": isDisabled && !ancestorDims ? "true" : undefined,
    "aria-disabled": isDisabled || undefined,
  };

  const { onClick, ...slotProps } = props;

  const linkAttrs = href
    ? {
        href: isDisabled ? undefined : href,
        target,
        rel: target === "_blank" ? "noopener noreferrer" : undefined,
      }
    : {};

  return (
    <Slot
      ref={ref}
      className={classes}
      {...dataAttrs}
      {...linkAttrs}
      {...slotProps}
      onClick={
        isDisabled
          ? href
            ? (e: React.MouseEvent) => e.preventDefault()
            : undefined
          : guardPortalClick(onClick)
      }
    />
  );
}

export {
  InteractiveStateful,
  type InteractiveStatefulProps,
  type InteractiveStatefulVariant,
  type InteractiveStatefulProminence,
  type InteractiveStatefulState,
  type InteractiveStatefulInteraction,
};
