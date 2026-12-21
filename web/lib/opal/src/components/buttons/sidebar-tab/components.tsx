"use client";

import "@opal/components/buttons/sidebar-tab/styles.css";
import React, { useContext } from "react";
import { flushSync } from "react-dom";
import type { ButtonType, IconFunctionComponent, RichStr } from "@opal/types";
import type { Route } from "next";
import {
  Interactive,
  type InteractiveStatefulInteraction,
  type InteractiveStatefulVariant,
} from "@opal/core";
import {
  SidebarLabelTooltipOffContext,
  useSidebarFolded,
} from "@opal/layouts/sidebar/context";
import { Text, Tooltip } from "@opal/components";
import { TextLoader } from "@opal/loaders/text-loader/components";
import { overflows } from "@opal/hooks/useOverflow";
import { cn } from "@opal/utils";
import { NavLink } from "@opal/navigation/components";

interface SidebarTabProps {
  /**
   * Collapses the label, showing only the icon.
   *
   * Leave this unset inside a sidebar: the enclosing `SidebarRoot` publishes
   * its fold state as a `data-folded` attribute, and CSS collapses the label.
   * Set it only to override that — outside a sidebar, or in a skeleton.
   */
  folded?: boolean;

  /** Marks this tab as the currently active/selected item. */
  selected?: boolean;

  /**
   * Sidebar color variant.
   * @default "sidebar-heavy"
   */
  variant?: Extract<
    InteractiveStatefulVariant,
    "sidebar-light" | "sidebar-heavy"
  >;

  /** Renders an empty spacer in place of the icon for nested items. */
  nested?: boolean;

  /** Disables the tab — applies muted colors and suppresses clicks. */
  disabled?: boolean;

  /** Shimmers a string label, for an item whose work is still in progress. */
  loading?: boolean;

  /**
   * Forces a visual state, e.g. `"hover"` while the tab's label is edited in
   * place, so it keeps its hover look. @default "rest"
   */
  interaction?: InteractiveStatefulInteraction;

  onClick?: React.MouseEventHandler<HTMLElement>;
  href?: string;

  /**
   * HTML button type for the click target. Ignored when `href` is set.
   * @default "button"
   */
  type?: ButtonType;
  icon?: IconFunctionComponent;
  children?: React.ReactNode;

  /**
   * The input that edits a string label in place. It takes the title's
   * place, so the icon and the text do not move, and the tab takes the look
   * of a focused input.
   */
  labelEditor?: React.ReactNode;

  /** Content rendered on the right side (e.g. action buttons). */
  rightChildren?: React.ReactNode;

  /**
   * `rightChildren` show at rest too, so the label keeps their room (1.5rem
   * by default, or the supplied CSS width)
   * at all times, not only on hover.
   */
  rightChildrenAtRest?: boolean | string;

  /** Tooltip shown on hover. Takes precedence over the label tooltip. */
  tooltip?: string | RichStr;
}

interface LabelTooltipProps {
  /** The tab's label, shown in full. */
  label: string | RichStr;

  /** Explicit fold state. Falls back to the enclosing sidebar's. */
  folded?: boolean;

  /** Whether the tab cuts its title off. */
  overflowing: boolean;

  children: React.ReactElement;
}

/**
 * Shows the full `label` on hover while the tab is folded, or while the
 * unfolded tab cuts the title off with an ellipsis. Its trigger is the
 * overlay that covers the whole tab, so the tab is the anchor, not the text.
 *
 * The fold state and the title's overflow are the parts CSS cannot express,
 * so they are split out: this component subscribes to them, and the tab does
 * not. On a fold, or when the title starts or stops overflowing, React
 * re-renders this wrapper alone — `children` is the same element it received
 * before, so nothing below it re-renders.
 *
 * The tooltip stays mounted and is suppressed instead of being added and
 * removed. Dropping it would change the tree shape, which remounts the
 * trigger.
 */
function LabelTooltip({
  label,
  folded,
  overflowing,
  children,
}: LabelTooltipProps) {
  const foldedFromSidebar = useSidebarFolded();
  const tooltipOff = useContext(SidebarLabelTooltipOffContext);

  const effectiveFolded = folded ?? foldedFromSidebar;

  return (
    <Tooltip
      tooltip={label}
      side="end"
      suppressed={tooltipOff || (!effectiveFolded && !overflowing)}
    >
      {children}
    </Tooltip>
  );
}

/**
 * Sidebar navigation tab built on `Interactive.Stateful` > `Interactive.Container`.
 *
 * Uses `sidebar-heavy` (default) or `sidebar-light` (via `variant`) variants
 * for color styling. The click target is an overlay control — a `NavLink` when
 * `href` is set, a `button` when only `onClick` is set — so both paths are
 * keyboard focusable. Supports `rightChildren` for inline actions, and folded
 * mode. A string label shows in a tooltip while folded or cut off.
 *
 * The label and `rightChildren` always render. The folded state hides them in
 * CSS — see `styles.css` — so folding a sidebar re-renders no tabs.
 */
function SidebarTab({
  folded,
  selected,
  variant = "sidebar-heavy",
  nested,
  disabled,
  loading,
  interaction,

  onClick,
  href,
  type,
  icon,
  rightChildren,
  rightChildrenAtRest,
  tooltip,
  children,
  labelEditor,
}: SidebarTabProps) {
  const Icon =
    icon ??
    (nested
      ? ((() => (
          <div className="w-4" aria-hidden="true" />
        )) as IconFunctionComponent)
      : null);

  // The label and `rightChildren` sit in one fold wrapper, so they fade
  // together. `rightChildren` stays absolutely positioned against the tab.
  const actions = rightChildren && (
    <div className="opal-sidebar-tab__actions">{rightChildren}</div>
  );

  const truncationSpacer = rightChildren && (
    <div
      className={cn(
        // A touch screen shows the actions at rest, so the title keeps
        // their room there.
        "w-0 group-hover/SidebarTab:w-6 no-hover:w-6",
        rightChildrenAtRest && "w-6"
      )}
      style={
        typeof rightChildrenAtRest === "string"
          ? { width: rightChildrenAtRest }
          : undefined
      }
    />
  );

  const label = typeof children === "string" ? children : undefined;
  const labelId = React.useId();
  // Measured when the tooltip can open, not on mount: a long list of tabs
  // would otherwise force a layout per tab each time it renders.
  const [overflowing, setOverflowing] = React.useState(false);
  const [focusVisible, setFocusVisible] = React.useState(false);
  const titleRef = React.useRef<HTMLElement | null>(null);
  const setTitleElement = React.useCallback((element: HTMLElement | null) => {
    titleRef.current = element;
    // A title that replaces the loader while the pointer rests on the tab.
    if (element?.closest(".opal-sidebar-tab")?.matches(":hover, :focus-within"))
      setOverflowing(overflows(element));
  }, []);
  // A pointer's result applies at once, as a suppressed tooltip ignores the
  // move that follows; focus can come during a commit, where React cannot
  // flush.
  const measureOverflow = (now: boolean) => {
    const title = titleRef.current;
    if (!title) return;
    const overflowing = overflows(title);
    if (now) flushSync(() => setOverflowing(overflowing));
    else setOverflowing(overflowing);
  };
  const labelProps =
    label !== undefined
      ? { "aria-label": label }
      : { "aria-labelledby": labelId };

  const overlayClassName = "absolute z-99 inset-0 rounded-08";
  const controlClassName = cn(
    overlayClassName,
    "opal-sidebar-tab__control",
    // Keyboard focus shows as the tab's hover look, with no outline.
    "cursor-pointer outline-hidden"
  );
  const overlay =
    !disabled && href ? (
      <NavLink
        href={href as Route}
        scroll={false}
        onClick={onClick}
        aria-current={selected ? "true" : undefined}
        {...labelProps}
        className={controlClassName}
      />
    ) : !disabled && onClick ? (
      <button
        type={type ?? "button"}
        onClick={onClick}
        {...labelProps}
        className={controlClassName}
      />
    ) : tooltip || label !== undefined ? (
      <div aria-hidden="true" className={overlayClassName} />
    ) : null;
  const trigger =
    overlay &&
    (tooltip ? (
      <Tooltip tooltip={tooltip} side="end">
        {overlay}
      </Tooltip>
    ) : label !== undefined ? (
      // Only a string label can stand in as its own tooltip.
      <LabelTooltip label={label} folded={folded} overflowing={overflowing}>
        {overlay}
      </LabelTooltip>
    ) : (
      overlay
    ));

  return (
    <div
      className="opal-sidebar-tab"
      data-folded={folded === undefined ? undefined : String(folded)}
      data-editing={labelEditor ? "" : undefined}
      onPointerEnter={() => measureOverflow(true)}
      onFocus={(event) => {
        measureOverflow(false);
        // Only the tab's own control, and only focus the keyboard gave it.
        setFocusVisible(
          event.target.classList.contains("opal-sidebar-tab__control") &&
            event.target.matches(":focus-visible")
        );
      }}
      onBlur={() => setFocusVisible(false)}
    >
      <Interactive.Stateful
        variant={variant}
        state={selected ? "selected" : "empty"}
        interaction={interaction ?? (focusVisible ? "hover" : undefined)}
        disabled={disabled}
        type="button"
        group="group/SidebarTab"
      >
        <Interactive.Container rounding={2} size="lg" width="full">
          {trigger}

          {label !== undefined ? (
            <div className="opal-sidebar-tab__row">
              <div className="opal-sidebar-tab__content">
                {Icon && (
                  <div className="opal-sidebar-tab__icon">
                    <Icon className="opal-sidebar-tab__icon-svg" />
                  </div>
                )}
                <div className="opal-sidebar-tab__fold">
                  {labelEditor ? (
                    labelEditor
                  ) : loading ? (
                    <TextLoader font="main-ui-body" truncate>
                      {label}
                    </TextLoader>
                  ) : (
                    <Text
                      font="main-ui-body"
                      color="inherit"
                      maxLines={1}
                      ref={setTitleElement}
                    >
                      {label}
                    </Text>
                  )}
                  {actions}
                </div>
              </div>
              {truncationSpacer && (
                <div className="opal-sidebar-tab__spacer">
                  {truncationSpacer}
                </div>
              )}
            </div>
          ) : (
            <div
              id={labelId}
              className="flex flex-row items-center gap-2 w-full"
            >
              {Icon && (
                <div className="relative z-100 flex items-center justify-center p-0.5">
                  <Icon className="h-4 w-4 text-text-03" />
                </div>
              )}
              <div className="opal-sidebar-tab__fold" data-label="element">
                {children}
                {actions}
              </div>
              {truncationSpacer}
            </div>
          )}
        </Interactive.Container>
      </Interactive.Stateful>
    </div>
  );
}

export { SidebarTab, type SidebarTabProps };
