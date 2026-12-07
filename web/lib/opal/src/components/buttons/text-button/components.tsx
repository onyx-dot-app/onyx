import "@opal/components/buttons/text-button/styles.css";
import type { HTMLAttributes } from "react";
import type { Route } from "next";
import { NavLink } from "@opal/navigation/components";
import { Interactive, type InteractiveStatelessProps } from "@opal/core";
import type { RichNodes, RichStr, WithoutStyles } from "@opal/types";
import { Text, type TextFont } from "@opal/components";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type TextButtonProps = Pick<InteractiveStatelessProps, "passive"> &
  WithoutStyles<Omit<HTMLAttributes<HTMLElement>, "color" | "children">> & {
    /** Font preset. Default: `"main-ui-body"`. */
    font?: TextFont;

    /** Prevent text wrapping. Default: `true` (unlike `Text`, which defaults to `false`). */
    nowrap?: boolean;

    /** Destination URL. When provided, the component renders as a link. */
    href?: string;

    /** Anchor `target` attribute (e.g. `"_blank"`). Only meaningful with `href`. */
    target?: string;

    /** `false` keeps the scroll position when the link opens. Only meaningful with `href`. */
    scroll?: boolean;

    /** Applies disabled styling and suppresses clicks/navigation. */
    disabled?: boolean;

    /** Plain string, `markdown()` for inline markdown, or `richNodes()`. */
    children: string | RichStr | RichNodes;
  };

// ---------------------------------------------------------------------------
// TextButton
// ---------------------------------------------------------------------------

/**
 * A clickable `Text` — same hover/active color animation as `Button` (driven
 * by `Interactive.Stateless`, always at `variant="default"` /
 * `prominence="tertiary"`), but with no `Interactive.Container` underneath:
 * no background, no border, no padding, no rounding. Props are intentionally
 * shaped like `Text` (`font`, `nowrap`, required `children`) rather than
 * `Button` (no `icon`/`rightIcon`, `variant`, `prominence`, `tooltip`, or
 * `size`).
 *
 * Renders its `<NavLink>`/`<button>` directly as `Interactive.Stateless`'s
 * single child — Radix `Slot` auto-merges `className`, data-attributes, and
 * `onClick` onto it (`className`/`style` are joined, handlers are chained,
 * everything else falls through), so no separate surface component is
 * needed the way `Button` needs `Interactive.Container`.
 */
function TextButton({
  font = "main-ui-body",
  nowrap = true,
  disabled,
  passive,
  href,
  target,
  scroll,
  children,
  ...rest
}: TextButtonProps) {
  const label = (
    <Text
      font={font}
      color="inherit"
      wordWrap={nowrap ? "whitespace-nowrap" : undefined}
    >
      {children}
    </Text>
  );

  return (
    <Interactive.Stateless
      type="button"
      variant="default"
      prominence="tertiary"
      disabled={disabled}
      passive={passive}
      href={href}
      target={target}
      {...rest}
    >
      {href && !disabled ? (
        <NavLink
          href={href as Route}
          target={target}
          scroll={scroll}
          rel={target === "_blank" ? "noopener noreferrer" : undefined}
          className="opal-text-label interactive-foreground"
        >
          {label}
        </NavLink>
      ) : (
        <button
          type="button"
          disabled={disabled}
          className="opal-text-label interactive-foreground"
        >
          {label}
        </button>
      )}
    </Interactive.Stateless>
  );
}

export { TextButton, type TextButtonProps };
