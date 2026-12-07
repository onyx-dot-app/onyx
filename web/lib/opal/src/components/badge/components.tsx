"use client";

import "@opal/components/badge/styles.css";
import type { IconFunctionComponent, RichStr, StatusColor } from "@opal/types";
import { BADGE_COLORS } from "@opal/components/badge/colors";
import { Tooltip } from "@opal/components/tooltip/components";
import type { TextColor } from "@opal/components/text/components";
import { Content } from "@opal/layouts";
import { cn } from "@opal/utils";

/** Height on the Tailwind scale: `4` is 1rem, `5` is 1.25rem, `6` is 1.5rem. */
type BadgeSize = 4 | 5 | 6;

type BadgeProps = {
  ref?: React.Ref<HTMLDivElement>;

  /** Optional icon component. */
  icon?: IconFunctionComponent;

  /** Badge label text. */
  title: string | RichStr;

  /**
   * Status color: the tinted background and the icon. Default: `"default"`.
   */
  color?: StatusColor;

  /**
   * Overrides the label's colour, as on `Content`: the icon keeps `color`'s,
   * except on `"default"`, where it follows. Unset, the label is `color`'s
   * text colour (`text-03` on the neutral badge).
   */
  titleColor?: Exclude<TextColor, "inherit">;

  /** Height on the Tailwind scale. Default: `4`. */
  size?: BadgeSize;

  /**
   * A tooltip on every hover. It replaces the full-title tooltip, so a cut
   * title shows only this. Use it instead of wrapping the badge in a
   * `Tooltip`.
   */
  tooltip?: string | RichStr;
};

/**
 * A small coloured label: an icon and a title in a tinted pill. The title
 * is always one line, capped at 10rem with an ellipsis. It does
 * nothing on click. For a removable, clickable or field pill, use `Tag`.
 */
function Badge({
  icon,
  title,
  color = "default",
  titleColor,
  size = 4,
  tooltip,
  ...rest
}: BadgeProps) {
  const badge = (
    <div
      {...rest}
      className={cn("opal-badge", BADGE_COLORS[color].bg)}
      data-size={size}
    >
      <Content
        {...(size === 4
          ? { font: "figure-small-value" as const }
          : { font: "secondary-body" as const })}
        width="fit"
        color={color}
        titleColor={titleColor ?? (color === "default" ? "text-03" : undefined)}
        icon={icon}
        title={title}
        titleMaxLines={1}
        titleOverflowTooltip={tooltip === undefined}
      />
    </div>
  );
  return (
    <Tooltip
      tooltip={tooltip ?? title}
      suppressed={tooltip === undefined}
      side="top"
    >
      {badge}
    </Tooltip>
  );
}

export { Badge, type BadgeProps, type BadgeSize };
export { BADGE_COLORS, badgeTextClass } from "@opal/components/badge/colors";
