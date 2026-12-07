export {
  Disabled,
  useAncestorDims,
  type DisabledProps,
} from "@opal/core/disabled/components";

export {
  Hoverable,
  type HoverableRootProps,
  type HoverableItemProps,
  type HoverableItemVariant,
} from "@opal/core/animations/components";

import { InteractiveStateless } from "@opal/core/interactive/stateless/components";
import { InteractiveStateful } from "@opal/core/interactive/stateful/components";
import { InteractiveContainer } from "@opal/core/interactive/container/components";
import { InteractiveSimple } from "@opal/core/interactive/simple/components";
import { Foldable } from "@opal/core/interactive/foldable/components";

const Interactive = {
  Simple: InteractiveSimple,
  Stateless: InteractiveStateless,
  Stateful: InteractiveStateful,
  Container: InteractiveContainer,
  Foldable,
};

export { Interactive };

export type {
  InteractiveStatelessProps,
  InteractiveStatelessVariant,
  InteractiveStatelessProminence,
  InteractiveStatelessInteraction,
} from "@opal/core/interactive/stateless/components";

export type {
  InteractiveStatefulProps,
  InteractiveStatefulVariant,
  InteractiveStatefulProminence,
  InteractiveStatefulState,
  InteractiveStatefulInteraction,
} from "@opal/core/interactive/stateful/components";

export type { InteractiveContainerProps } from "@opal/core/interactive/container/components";

export type { FoldableProps } from "@opal/core/interactive/foldable/components";

export type { InteractiveSimpleProps } from "@opal/core/interactive/simple/components";
