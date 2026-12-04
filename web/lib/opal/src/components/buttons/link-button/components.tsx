import "@opal/components/buttons/link-button/styles.css";
import type { RichStr } from "@opal/types";
import { Tooltip, type TooltipSide } from "@opal/components/tooltip/components";
import SvgExternalLink from "@opal/icons/external-link";
import { useAncestorDims } from "@opal/core/disabled/components";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

interface LinkButtonProps {
  /** Visible label. Always rendered as underlined link text. */
  children: string;

  /** Destination URL. When provided, the component renders as an `<a>`. */
  href?: string;

  /** Anchor `target` attribute (e.g. `"_blank"`). Only meaningful with `href`. */
  target?: string;

  /** Click handler. When provided without `href`, the component renders as a `<button>`. */
  onClick?: () => void;

  /**
   * Shows the trailing external-link glyph. Turn off for in-app links and
   * link-styled actions.
   * @default true
   */
  external?: boolean;

  /** Applies disabled styling + suppresses navigation/clicks. */
  disabled?: boolean;

  /** Tooltip text shown on hover. Pass `markdown(...)` for inline markdown. */
  tooltip?: string | RichStr;

  /** Which side the tooltip appears on. @default "top" */
  tooltipSide?: TooltipSide;
}

// ---------------------------------------------------------------------------
// LinkButton
// ---------------------------------------------------------------------------

/**
 * A bare, anchor-styled link with an optional trailing external-link glyph.
 * Renders as `<a>` when given `href`, or `<button>` when given `onClick`. Intended
 * for inline references — "Pricing", "Docs", etc. — not for interactive
 * surfaces that need hover backgrounds or prominence tiers (use `Button`
 * for those).
 *
 * Deliberately does NOT use `Interactive.Stateless` / `Interactive.Container`
 * — those come with height/rounding/padding and a colour matrix that are
 * wrong for an inline text link. Styling is kept to: underlined label,
 * optional external-link icon, a subtle color shift on hover, and disabled
 * opacity.
 */
function LinkButton({
  children,
  href,
  target,
  onClick,
  external = true,
  disabled,
  tooltip,
  tooltipSide = "top",
}: LinkButtonProps) {
  const ancestorDims = useAncestorDims();
  const inner = (
    <>
      <span className="opal-link-label font-secondary-body">{children}</span>
      {/* The glyph is aria-hidden, so new-window behavior needs a spoken cue. */}
      {target === "_blank" && (
        <span className="sr-only">(opens in new tab)</span>
      )}
      {external && <SvgExternalLink size={12} aria-hidden />}
    </>
  );

  // Always stop propagation so clicks don't bubble to interactive ancestors
  // (cards, list rows, etc. that commonly wrap a LinkButton). If disabled,
  // also preventDefault on anchors so the browser doesn't navigate.
  const handleAnchorClick = (e: React.MouseEvent<HTMLAnchorElement>) => {
    e.stopPropagation();
    if (disabled) e.preventDefault();
  };

  const handleButtonClick = (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    if (disabled) return;
    onClick?.();
  };

  const element = href ? (
    <a
      className="opal-link-button"
      href={disabled ? undefined : href}
      target={target}
      rel={target === "_blank" ? "noopener noreferrer" : undefined}
      aria-disabled={disabled || undefined}
      data-disabled={(disabled && !ancestorDims) || undefined}
      onClick={handleAnchorClick}
    >
      {inner}
    </a>
  ) : (
    <button
      type="button"
      className="opal-link-button"
      onClick={handleButtonClick}
      disabled={disabled}
      data-disabled={(disabled && !ancestorDims) || undefined}
    >
      {inner}
    </button>
  );

  return (
    <Tooltip tooltip={tooltip} side={tooltipSide}>
      {element}
    </Tooltip>
  );
}

export { LinkButton, type LinkButtonProps };
