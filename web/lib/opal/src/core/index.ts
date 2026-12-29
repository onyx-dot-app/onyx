/* Disabled */
export {
  Disabled,
  useAncestorDims,
  type DisabledProps,
} from "@opal/core/disabled/components";

/* Animations (formerly Hoverable) */
export {
  Hoverable,
  type HoverableRootProps,
  type HoverableItemProps,
  type HoverableItemVariant,
} from "@opal/core/animations/components";

/* Border */
export {
  Border,
  borderAttributes,
  type BorderProps,
  type BorderColor,
} from "@opal/core/interactive/border/components";

/* Surface */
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
} from "@opal/core/interactive/surface/components";

/* Interactive — compound component */
import { InteractiveContainer } from "@opal/core/interactive/container/components";

const Interactive = {
  Container: InteractiveContainer,
};

export { Interactive };

/* Interactive — types */
export type { InteractiveContainerProps } from "@opal/core/interactive/container/components";
