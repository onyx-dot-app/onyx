import { Interactive, type InteractiveStatelessProps } from "@opal/core";
import type {
  ContainerSizeVariants,
  DistributiveOmit,
  ExtremaSizeVariants,
  RichStr,
  Rounding,
} from "@opal/types";
import { type TooltipSide, Tooltip } from "@opal/components";
import { ButtonLabel } from "@opal/components/buttons/button/label";
import type { IconFunctionComponent } from "@opal/types";
import { iconWrapper } from "@opal/components/buttons/icon-wrapper";
import { resolveTriggerInteraction } from "@opal/components/buttons/trigger-interaction";
import { cn } from "@opal/utils";

type ButtonContentProps =
  | {
      icon?: IconFunctionComponent;
      children: string | RichStr;
      rightIcon?: IconFunctionComponent;
      responsiveHideText?: never;
    }
  | {
      icon: IconFunctionComponent;
      children?: string | RichStr;
      rightIcon?: IconFunctionComponent;
      responsiveHideText?: boolean;
    };

// `download` saves the link's target as a file, so it needs `href`.
type ButtonLinkProps =
  | { href: string; download?: string | true }
  | { href?: string; download?: never };

type ButtonProps = DistributiveOmit<InteractiveStatelessProps, "children"> &
  ButtonContentProps &
  ButtonLinkProps & {
    /**
     * Size preset — controls gap, text size, and Container height/rounding.
     */
    size?: ContainerSizeVariants;
    rounding?: Rounding;

    /** Tooltip text shown on hover. `markdown()` gives it a link. */
    tooltip?: string | RichStr;

    /** Width preset. `"fit"` shrink-wraps, `"full"` stretches to parent width. */
    width?: ExtremaSizeVariants;

    /** Which side the tooltip appears on. */
    tooltipSide?: TooltipSide;

    /** Applies disabled styling and suppresses clicks. */
    disabled?: boolean;
  };

function Button({
  icon: Icon,
  children,
  rightIcon: RightIcon,
  size = "lg",
  rounding,
  type = "button",
  width,
  tooltip,
  tooltipSide = "top",
  responsiveHideText = false,
  disabled,
  interaction,
  ...interactiveProps
}: ButtonProps) {
  const isLarge = size === "lg";
  // Medium follows the UI Library spec: a semibold label with 4px of side
  // padding, 2px on the side next to an icon, and no gap to the icon.
  const isMedium = size === "md";
  const squareBorder = interactiveProps.prominence === "secondary" && !children;
  // Only a popup trigger takes the open look: Popover, Dropdown and Dialog
  // triggers set `aria-haspopup`, a Collapsible or disclosure toggle sets
  // `data-state` but opens no popup. An open secondary trigger keeps its rest
  // fill; the stateless styles give it an outline instead of the hover look.
  const popup = interactiveProps["aria-haspopup"];
  const isPopupTrigger =
    popup !== undefined && popup !== false && popup !== "false";
  const resolvedInteraction =
    isPopupTrigger && interactiveProps.prominence !== "secondary"
      ? resolveTriggerInteraction(interaction, interactiveProps)
      : interaction;

  const labelEl = children ? (
    <ButtonLabel
      font={
        isLarge
          ? "main-ui-body"
          : isMedium
            ? "secondary-action"
            : "secondary-body"
      }
      padStart={isMedium && !Icon}
      padEnd={isMedium && !RightIcon}
      disabled={!!disabled}
      responsiveHide={responsiveHideText}
    >
      {children}
    </ButtonLabel>
  ) : null;

  const button = (
    <Interactive.Stateless
      type={type}
      disabled={disabled}
      interaction={resolvedInteraction}
      {...interactiveProps}
    >
      <Interactive.Container
        type={type}
        border={interactiveProps.prominence === "secondary" ? "solid" : "none"}
        size={size}
        width={width}
        rounding={rounding ?? (isLarge ? 3 : size === "2xs" ? 1 : 2)}
      >
        <div
          className={cn(
            "flex flex-row items-center",
            isMedium && children ? "gap-0" : "gap-1"
          )}
        >
          {iconWrapper(Icon, size, !!children, squareBorder)}

          {labelEl}
          {responsiveHideText ? (
            <span className="hidden md:inline-flex">
              {iconWrapper(RightIcon, size, !!children, squareBorder)}
            </span>
          ) : (
            iconWrapper(RightIcon, size, !!children, squareBorder)
          )}
        </div>
      </Interactive.Container>
    </Interactive.Stateless>
  );

  return (
    <Tooltip tooltip={tooltip} side={tooltipSide}>
      {button}
    </Tooltip>
  );
}

export { Button, type ButtonProps };
