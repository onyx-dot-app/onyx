import "@opal/core/interactive/shared.css";
import "@opal/core/interactive/stateless/styles.css";
import React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cn } from "@opal/utils";
import { guardPortalClick } from "@opal/core/interactive/utils";
import type { ButtonType, WithoutStyles } from "@opal/types";
import type {
  InteractiveContract,
  InteractiveVariant,
  InteractiveProminence,
} from "@onyx-ai/shared/contracts";
import { useAncestorDims } from "@opal/core/disabled/context";

// `variant`/`prominence`/`disabled` come from the shared InteractiveContract. Opal
// re-exports the unions under its `InteractiveStateless*` names so web code imports
// the Interactive family from `@opal/core`, not `@onyx-ai/shared`. `interaction`
// stays web-local — `hover` has no meaning on touch.
type InteractiveStatelessVariant = InteractiveVariant;
type InteractiveStatelessProminence = InteractiveProminence;
type InteractiveStatelessInteraction = "rest" | "hover" | "active";

/**
 * Props for {@link InteractiveStateless}.
 *
 * `variant`, `prominence`, and `disabled` come from the shared
 * {@link InteractiveContract}; the rest are web-specific wiring.
 */
interface InteractiveStatelessProps
  extends
    InteractiveContract,
    WithoutStyles<React.HTMLAttributes<HTMLElement>> {
  ref?: React.Ref<HTMLElement>;

  /**
   * JS-controllable interaction state override.
   *
   * - `"rest"` — default appearance (no override)
   * - `"hover"` — forces hover visual state
   * - `"active"` — forces active/pressed visual state
   *
   * @default "rest"
   */
  interaction?: InteractiveStatelessInteraction;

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
   * Tailwind group class (e.g. `"group/Card"`) for `group-hover:*` utilities.
   */
  group?: string;

  /**
   * HTML button type. When set to `"submit"`, `"button"`, or `"reset"`, the
   * element is treated as inherently interactive for cursor styling purposes
   * even without an explicit `onClick` or `href`.
   */
  type?: ButtonType;

  form?: string;

  /**
   * URL to navigate to when clicked. Passed through Slot to the child.
   */
  href?: string;

  /**
   * Link target (e.g. `"_blank"`). Only used when `href` is provided.
   */
  target?: string;

  /**
   * Saves the `href` target as a file instead of opening it: a file name, or
   * `true` to keep the server's name. Only used when `href` is provided.
   */
  download?: string | true;
}

/**
 * Stateless interactive surface primitive.
 *
 * The foundational building block for buttons, links, and any clickable
 * element that does not maintain selection state. Applies variant/prominence
 * color styling via CSS data-attributes and merges onto a single child
 * element via Radix `Slot`.
 *
 * Disabled state is controlled via the `disabled` prop.
 */
function InteractiveStateless({
  ref,
  variant = "default",
  prominence = "primary",
  interaction = "rest",
  group,
  type,
  href,
  target,
  download,
  disabled,
  passive,
  ...props
}: InteractiveStatelessProps) {
  const ancestorDims = useAncestorDims();
  const isDisabled = !!disabled;

  // onClick/href are always passed directly — Stateless is the outermost Slot,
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
    "data-passive": isPassive ? "true" : undefined,
    "data-interaction": interaction !== "rest" ? interaction : undefined,
    "data-disabled": isDisabled && !ancestorDims ? "true" : undefined,
    "aria-disabled": isDisabled || undefined,
  };

  const { onClick, ...slotProps } = props;

  const linkAttrs = href
    ? {
        href: isDisabled ? undefined : href,
        download: isDisabled ? undefined : download,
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
  InteractiveStateless,
  type InteractiveStatelessProps,
  type InteractiveStatelessVariant,
  type InteractiveStatelessProminence,
  type InteractiveStatelessInteraction,
};
