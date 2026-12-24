import "@opal/components/buttons/attachment-item-button/styles.css";
import type React from "react";
import { Interactive, type InteractiveStatefulProps } from "@opal/core";
import type { IconFunctionComponent, RichStr, Spacing } from "@opal/types";
import { InputCheckbox, Tooltip, type TooltipSide } from "@opal/components";
import {
  composeKeyHandler,
  guardNestedInteractiveClick,
  handleRowKeyDown,
  handleRowKeyUp,
} from "@opal/components/buttons/row-interaction";
import { Content } from "@opal/layouts";

/**
 * The leading tile shows exactly one thing: an icon on the tinted tile, or an
 * image filling it. The union keeps the two exclusive, and makes `imageAlt`
 * mandatory the moment an image appears — the tile owns its chrome (size,
 * rounding, fit), so neither arm is a free-form slot.
 */
type AttachmentItemButtonTileProps =
  | {
      /** Icon centered on the tinted tile. */
      icon: IconFunctionComponent;
      imageSrc?: never;
      imageAlt?: never;
    }
  | {
      /** Image filling the tile (`object-fit: cover`, tile rounding). */
      imageSrc: string;
      /** Alt text for the image. Required — the image is content, not chrome. */
      imageAlt: string;
      icon?: never;
    };

/**
 * The `Content` props a row actually uses — enumerated rather than spread,
 * so that everything a caller passes which is *not* here is DOM, and reaches
 * the row element (the `RowContentProps` doctrine from `LineItemButton`).
 *
 * `sizePreset` and `variant` are deliberately not exposed: every attachment
 * row renders the same `main-ui`/`section` Content. The tile is this
 * component's identity; the Content axis stays frozen.
 */
type AttachmentItemButtonContentProps = {
  /** Main label. */
  title: string | RichStr;

  /**
   * Cap the title at N lines and truncate the rest. Defaults to `1` — these
   * rows show user-authored names (file names, token names).
   *
   * @default 1
   */
  titleMaxLines?: number;

  /** Secondary line under the title. */
  description?: string | RichStr;

  /**
   * Cap the description at N lines and truncate the rest.
   *
   * @default 1
   */
  descriptionMaxLines?: number;

  /** Enable inline editing of the title (Content's pencil affordance). */
  editable?: boolean;

  /** Called when the user commits a title edit. */
  onTitleChange?: (newTitle: string) => void | Promise<void>;
};

/**
 * A row that reacts to hover is a row that a click acts on. So the row takes
 * exactly one of three arms: an `onClick`, an `href`, or `passive`, which
 * drops the hover, focus and pressed states with the control semantics.
 */
type AttachmentItemButtonModeProps =
  | {
      /** The action of a click, or of Enter or Space, on the row. */
      onClick: NonNullable<InteractiveStatefulProps["onClick"]>;
      href?: never;
      target?: never;
      passive?: never;
    }
  | {
      /** Makes the row a link. */
      href: string;
      target?: InteractiveStatefulProps["target"];
      onClick?: InteractiveStatefulProps["onClick"];
      passive?: never;
    }
  | {
      /**
       * A row with no action: no hover, focus or pressed state, no button
       * role and no tab stop. The buttons in `rightChildren` stay active.
       */
      passive: true;
      onClick?: never;
      href?: never;
      target?: never;
    };

type AttachmentItemButtonOwnProps = Pick<
  InteractiveStatefulProps,
  "state" | "interaction" | "group" | "ref" | "disabled"
> &
  AttachmentItemButtonModeProps & {
    /**
     * Surface intensity at rest — hover, selected and disabled palettes
     * stay the same across all three.
     *
     * - `"primary"` — rests on `background-tint-00` (elevated rows on a card)
     * - `"secondary"` — rests on `background-tint-01` (rows on a plain page surface)
     * - `"tertiary"` — transparent at rest
     *
     * @default "tertiary"
     */
    prominence?: "primary" | "secondary" | "tertiary";

    /**
     * Draws a 1px border inside the row. The padding gives up that 1px, so
     * the tile keeps its place and the row stays 44px tall.
     *
     * @default false
     */
    border?: boolean;

    /** Tooltip text shown on hover. */
    tooltip?: string;

    /** Which side the tooltip appears on. @default "top" */
    tooltipSide?: TooltipSide;

    /**
     * Content rendered between the title group and the action slot. Expands
     * to fill the free width, so callers place counts, metadata or timestamps
     * here and align them inside the slot.
     */
    centerChildren?: React.ReactNode;

    /**
     * More space between the title and `centerChildren`, in {@link Spacing}
     * steps (`N / 4` rem), on top of the row's own gap.
     *
     * @default 0
     */
    gap?: Spacing;

    /**
     * Trailing action slot. Keeps a minimum width of `--spacing-block-36`
     * even when empty or hover-hidden, so rows with and without actions align
     * and hover-revealed buttons cause no layout shift.
     */
    rightChildren?: React.ReactNode;
  };

/**
 * `title` is omitted from the DOM attributes because the row already means
 * something by it — its label — and the native attribute would put two
 * meanings in one prop. `children` is omitted because a row renders none:
 * its content comes from `title` and friends.
 */
type AttachmentItemButtonProps = AttachmentItemButtonOwnProps &
  AttachmentItemButtonTileProps &
  AttachmentItemButtonContentProps &
  Omit<React.HTMLAttributes<HTMLDivElement>, "title" | "children">;

function AttachmentItemButton({
  prominence = "tertiary",
  state,
  interaction,
  onClick,
  href,
  target,
  group,
  ref,
  disabled,
  passive,

  border = false,
  tooltip,
  tooltipSide = "top",

  icon: Icon,
  imageSrc,
  imageAlt,

  title,
  titleMaxLines = 1,
  description,
  descriptionMaxLines = 1,
  editable,
  onTitleChange,
  centerChildren,
  gap = 0,
  rightChildren,

  role,
  tabIndex,
  onKeyDown,
  onKeyUp,

  ...rowProps
}: AttachmentItemButtonProps) {
  // See row-interaction.ts: the row is a focusable div (role="button") so
  // interactive `rightChildren` don't nest a <button> inside a <button>.
  const rowButtonProps: Pick<
    React.HTMLAttributes<HTMLDivElement>,
    "role" | "tabIndex" | "onKeyDown" | "onKeyUp"
  > = passive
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
      variant="select-heavy"
      prominence={prominence}
      state={state}
      interaction={interaction}
      onClick={guardNestedInteractiveClick(onClick)}
      href={href}
      target={target}
      group={group}
      ref={ref}
      disabled={disabled}
      passive={passive}
    >
      <Interactive.Container
        width="full"
        size="fit"
        rounding={3}
        border={border}
        {...rowProps}
        {...rowButtonProps}
      >
        <div
          className="opal-attachment-item-button"
          data-border={border ? "true" : undefined}
        >
          <div className="opal-attachment-item-button-title">
            <div className="opal-attachment-item-button-tile">
              {state === "selected" ? (
                <span inert aria-hidden className="contents">
                  <InputCheckbox checked readOnly />
                </span>
              ) : imageSrc ? (
                <img
                  src={imageSrc}
                  alt={imageAlt}
                  className="opal-attachment-item-button-image"
                />
              ) : (
                Icon && <Icon className="opal-attachment-item-button-icon" />
              )}
            </div>
            <Content
              font="main-ui-action"
              color="interactive"
              title={title}
              titleMaxLines={titleMaxLines}
              description={description}
              descriptionMaxLines={descriptionMaxLines}
              editable={editable}
              onTitleChange={onTitleChange}
              width="full"
            />
          </div>
          {centerChildren != null && (
            <div
              className="opal-attachment-item-button-center"
              style={gap ? { paddingInlineStart: `${gap / 4}rem` } : undefined}
            >
              {centerChildren}
            </div>
          )}
          <div className="opal-attachment-item-button-action">
            {rightChildren}
          </div>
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

export { AttachmentItemButton, type AttachmentItemButtonProps };
