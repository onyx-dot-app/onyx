import "@opal/core/interactive/shared.css";
import "@opal/core/interactive/surface/plain.css";
import "@opal/core/interactive/surface/select.css";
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

/** A surface with no selection: a button, a link, a clickable row. */
type SurfacePlainVariant = InteractiveVariant;

/** A selectable surface whose look at rest has a prominence. */
type SurfaceProminentSelectVariant = "select-heavy" | "select-filter";

/** A selectable surface with one look at rest. */
type SurfaceFixedSelectVariant =
  | "select-light"
  | "select-card"
  | "select-input"
  | "sidebar-heavy"
  | "sidebar-light";

type SurfaceSelectVariant =
  | SurfaceProminentSelectVariant
  | SurfaceFixedSelectVariant;

type SurfaceVariant = SurfacePlainVariant | SurfaceSelectVariant;
type SurfaceProminence = InteractiveProminence;
type SurfaceSelectProminence = "primary" | "secondary" | "tertiary";
type SurfaceState = "empty" | "filled" | "selected";
// `interaction` is web-local: `hover` has no meaning on touch.
type SurfaceInteraction = "rest" | "hover" | "active";

/** The props that every surface has, whatever its variant. */
interface SurfaceBaseProps extends WithoutStyles<
  React.HTMLAttributes<HTMLElement>
> {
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
  interaction?: SurfaceInteraction;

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

  /**
   * Applies variant-specific disabled colors and suppresses clicks.
   */
  disabled?: boolean;
}

/**
 * A surface with no selection. `variant`, `prominence` and `disabled` come
 * from the shared {@link InteractiveContract}.
 *
 * `variant` is the colour family and `prominence` its strength at rest.
 * Every pair has a look.
 */
interface SurfacePlainProps extends SurfaceBaseProps, InteractiveContract {
  state?: never;
}

/**
 * A selectable surface whose look at rest has a prominence.
 *
 * - `"select-heavy"` — tinted selected background (list rows, model pickers)
 * - `"select-filter"` — empty/filled rest on tint-01; selected uses inverted
 *   tint backgrounds and inverted text (filter buttons)
 */
interface SurfaceProminentSelectProps extends SurfaceBaseProps {
  variant: SurfaceProminentSelectVariant;

  /**
   * Surface intensity at rest. It affects only the at-rest empty/filled
   * backgrounds: hover, active, selected and disabled stay the variant's own.
   *
   * - `"primary"` — `select-heavy` rests on `background-tint-00`
   * - `"secondary"` — `select-heavy` rests on `background-tint-01`, and
   *   `select-filter` on `background-tint-00`
   * - `"tertiary"` — the variant's base look
   *
   * @default "tertiary"
   */
  prominence?: SurfaceSelectProminence;

  /**
   * The current value state of this element.
   *
   * - `"empty"` — no value / unset
   * - `"filled"` — has a value but not actively selected
   * - `"selected"` — actively chosen / focused
   *
   * @default "empty"
   */
  state?: SurfaceState;
}

/**
 * A selectable surface with one look at rest, so it has no prominence.
 *
 * - `"select-light"` — transparent selected background (inline toggles)
 * - `"select-card"` — like select-heavy, but filled has a visible background
 *   (cards, larger surfaces)
 * - `"select-input"` — rests at neutral-00 (matches the input bar)
 * - `"sidebar-heavy"` — sidebar items: muted when unselected, bold when
 *   selected
 * - `"sidebar-light"` — sidebar items: uniformly muted across all states
 */
interface SurfaceFixedSelectProps extends SurfaceBaseProps {
  variant: SurfaceFixedSelectVariant;
  prominence?: never;

  /**
   * The current value state of this element.
   *
   * @default "empty"
   */
  state?: SurfaceState;
}

/** A selectable surface: it has a `state`, and its variant names its look. */
type SurfaceSelectProps = SurfaceProminentSelectProps | SurfaceFixedSelectProps;

/**
 * Props for {@link Surface}. The variant decides which of `prominence` and
 * `state` exist, so a prop with no look for that variant does not compile.
 */
type SurfaceProps = SurfacePlainProps | SurfaceSelectProps;

const PLAIN_VARIANTS: ReadonlySet<SurfaceVariant> = new Set<SurfaceVariant>([
  "default",
  "action",
  "danger",
]);
const PROMINENT_SELECT_VARIANTS: ReadonlySet<SurfaceVariant> =
  new Set<SurfaceVariant>(["select-heavy", "select-filter"]);

/**
 * The interactive surface primitive.
 *
 * The foundational building block for a button, a link, a row, a toggle, a
 * card or a sidebar item. It applies the colours of its variant through CSS
 * data-attributes and merges onto a single child element via Radix `Slot`.
 *
 * Three props give the colour, as on `Button`: `variant` (the family),
 * `prominence` (the strength at rest) and `state` (the selection). The
 * variant decides which of the last two it has.
 */
function Surface({
  ref,
  variant = "default",
  prominence,
  state,
  interaction = "rest",
  group,
  type,
  href,
  target,
  download,
  disabled,
  passive,
  ...props
}: SurfaceProps) {
  const ancestorDims = useAncestorDims();
  const isDisabled = !!disabled;
  const isPlain = PLAIN_VARIANTS.has(variant);

  // onClick/href are always passed directly — Surface is the outermost Slot,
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
    "data-interactive-prominence": isPlain
      ? (prominence ?? "primary")
      : PROMINENT_SELECT_VARIANTS.has(variant)
        ? (prominence ?? "tertiary")
        : undefined,
    "data-interactive-state": isPlain ? undefined : (state ?? "empty"),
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
  Surface,
  type SurfaceProps,
  type SurfacePlainProps,
  type SurfaceSelectProps,
  type SurfaceProminentSelectProps,
  type SurfaceFixedSelectProps,
  type SurfaceVariant,
  type SurfacePlainVariant,
  type SurfaceSelectVariant,
  type SurfaceProminence,
  type SurfaceSelectProminence,
  type SurfaceState,
  type SurfaceInteraction,
};
