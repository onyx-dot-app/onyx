import type React from "react";
import { Interactive, type InteractiveStatefulProps } from "@opal/core";
import type {
  ExtremaSizeVariants,
  IconFunctionComponent,
  RichNodes,
  RichStr,
  Rounding,
} from "@opal/types";
import { Tooltip, type TooltipSide } from "@opal/components";
import type { BadgeProps } from "@opal/components/badge/components";
import { ContentAction } from "@opal/layouts";
import type {
  ContentColor,
  ContentExtrasFont,
} from "@opal/layouts/content/components";
import type { TextColor } from "@opal/components/text/components";
import {
  composeKeyHandler,
  guardNestedInteractiveClick,
  handleRowKeyDown,
  handleRowKeyUp,
} from "@opal/components/buttons/row-interaction";

/**
 * The `ContentAction` props a row actually uses. Listed rather than spread, so
 * that everything a caller passes which is *not* here is DOM, and reaches the
 * row element instead of being accepted and silently dropped.
 */
type RowContentProps = {
  /** Main label. */
  title: string | RichStr;

  /**
   * Cap the title at N lines and truncate the rest. Unset wraps without a
   * limit, so a row showing a user-authored name usually wants `1`.
   */
  titleMaxLines?: number;

  /** Leading icon. */
  icon?: IconFunctionComponent;

  /** Secondary line under the title. */
  description?: string | RichStr | RichNodes;

  /** Muted text beside the title, like "(Default)". */
  suffix?: string;

  badge?: BadgeProps | BadgeProps[];

  /**
   * Cap the description at N lines and truncate the rest. Unset wraps without
   * a limit, so a row showing user-authored text usually wants `1`.
   */
  descriptionMaxLines?: number;

  /** Content after the label — an action button, a count, a chevron. */
  rightChildren?: React.ReactNode;

  /** The title's font, which sets every size. @default "main-ui-action" */
  font?: ContentExtrasFont;

  /**
   * Content colour mode. `"interactive"` is what lets the row's hover,
   * selected and disabled colours reach its title and icon; anything else
   * opts out of that.
   *
   * @default "interactive"
   */
  color?: ContentColor;

  /** Overrides the title colour only, as on `Content`. */
  titleColor?: Exclude<TextColor, "inherit">;

  /** Strike the label through, e.g. a row switched off. */
  strikethrough?: boolean;

  /**
   * Padding around the inner `ContentAction`, on top of the row's own inset.
   * Narrowed to the four `Interactive.Container` applies at its size presets,
   * which is what lines a label up with an adjacent button.
   *
   * @default 0.5
   */
  padding?: 0 | 0.5 | 1 | 2;
};

/**
 * `presentational` and `href` are mutually exclusive. An anchor is a native
 * control — focusable, activated by Enter — which is exactly what the
 * presentational mode promises the row will not be.
 */
type LineItemButtonModeProps =
  | {
      /**
       * Render the row as plain markup inside another interactive primitive
       * (e.g. Radix Select.Item, a selectable table row): no button role, no
       * tab stop, no Enter/Space activation. The row keeps its interactive
       * palette — drive it with `state` / `selectVariant` / `interaction`
       * from the owning control. `role`, `tabIndex` and the key handlers
       * still pass through, so the owner can substitute its own semantics.
       */
      presentational: true;
      href?: never;
      target?: never;
    }
  | ({ presentational?: false } & Pick<
      InteractiveStatefulProps,
      "href" | "target"
    >);

type LineItemButtonOwnProps = Pick<
  InteractiveStatefulProps,
  "state" | "interaction" | "onClick" | "group" | "ref" | "disabled"
> &
  LineItemButtonModeProps & {
    /** Interactive select variant. @default "select-light" */
    selectVariant?: "select-light" | "select-heavy";

    /** Corner rounding step (height is always content-driven). @default 3 */
    rounding?: Rounding;

    /** Container width. @default "full" */
    width?: ExtremaSizeVariants;

    /** Tooltip shown on hover. Accepts markdown, e.g. a link. */
    tooltip?: string | RichStr;

    /** Which side the tooltip appears on. @default "top" */
    tooltipSide?: TooltipSide;
  };

/**
 * `title` and `color` are omitted from the DOM attributes because the row
 * already means something by them — its label and its colour mode — and the
 * native attributes would put two meanings in one prop. `children` is omitted
 * because a row renders none: its content comes from `title` and friends.
 */
type LineItemButtonProps = LineItemButtonOwnProps &
  RowContentProps &
  Omit<React.HTMLAttributes<HTMLDivElement>, "title" | "color" | "children">;

function LineItemButton({
  selectVariant = "select-light",
  state,
  interaction,
  onClick,
  href,
  target,
  group,
  ref,
  disabled,

  rounding = 3,
  width = "full",
  tooltip,
  tooltipSide = "top",
  presentational,

  title,
  titleMaxLines,
  icon,
  description,
  descriptionMaxLines,
  suffix,
  badge,
  rightChildren,
  font,
  strikethrough,
  padding,

  color = "interactive",
  titleColor,

  role,
  tabIndex,
  onKeyDown,
  onKeyUp,

  ...rowProps
}: LineItemButtonProps) {
  const rowButtonProps: Pick<
    React.HTMLAttributes<HTMLDivElement>,
    "role" | "tabIndex" | "onKeyDown" | "onKeyUp"
  > = presentational
    ? { role: role ?? "presentation", tabIndex, onKeyDown, onKeyUp }
    : href
      ? { role, tabIndex, onKeyDown, onKeyUp }
      : {
          role: role ?? "button",
          tabIndex: tabIndex ?? 0,
          onKeyDown: composeKeyHandler(onKeyDown, handleRowKeyDown),
          onKeyUp: composeKeyHandler(onKeyUp, handleRowKeyUp),
        };

  const item = (
    <Interactive.Stateful
      variant={selectVariant}
      state={state}
      interaction={interaction}
      onClick={guardNestedInteractiveClick(onClick)}
      href={href}
      target={target}
      group={group}
      ref={ref}
      disabled={disabled}
    >
      <Interactive.Container
        width={width}
        size="fit"
        rounding={rounding}
        {...rowProps}
        {...rowButtonProps}
      >
        <div className="w-full p-1.5">
          <ContentAction
            title={title}
            titleMaxLines={titleMaxLines}
            icon={icon}
            description={description}
            descriptionMaxLines={descriptionMaxLines}
            suffix={suffix}
            badge={badge}
            rightChildren={rightChildren}
            center={!description}
            font={font}
            strikethrough={strikethrough}
            color={color}
            titleColor={titleColor}
            padding={padding ?? 0.5}
          />
        </div>
      </Interactive.Container>
    </Interactive.Stateful>
  );

  return (
    <Tooltip tooltip={tooltip} side={tooltipSide}>
      {item}
    </Tooltip>
  );
}

export { LineItemButton, type LineItemButtonProps };
