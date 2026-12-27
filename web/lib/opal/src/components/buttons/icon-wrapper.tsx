import type { ContainerSizeVariants } from "@opal/types";
import type { IconFunctionComponent } from "@opal/types";
import { cn } from "@opal/utils";

const iconVariants = {
  lg: { padding: "p-0.5", size: 1 },
  md: { padding: "p-0.5", size: 1 },
  sm: { padding: "p-0", size: 1 },
  xs: { padding: "p-0.5", size: 0.75 },
  "2xs": { padding: "p-0", size: 0.75 },
  fit: { padding: "p-0.5", size: 1 },
} as const;

function iconWrapper(
  Icon: IconFunctionComponent | undefined,
  size: ContainerSizeVariants,
  includeSpacer: boolean,
  /** The icon fills a bordered icon-only button: it gives 1px a side to the
   *  border, so the button stays square. */
  bordered = false
) {
  const { padding, size: s } = iconVariants[size];
  const p = bordered && padding === "p-0.5" ? "p-px" : padding;

  return Icon ? (
    <div className={cn("interactive-foreground-icon", p)}>
      <Icon
        className="shrink-0"
        style={{
          height: `${s}rem`,
          width: `${s}rem`,
        }}
      />
    </div>
  ) : includeSpacer ? (
    <div />
  ) : null;
}

export { iconWrapper, iconVariants };
