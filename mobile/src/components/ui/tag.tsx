// RN port of Opal Tag (web/lib/opal/src/components/tag/): a gray pill around a secondary-preset
// icon and title. With `onPress` it is a button. Touch has no hover, so the tooltip that web shows
// on hover, and the full title of a capped tag, open on tap in a Popover above the tag. The
// remove, disabled, icon color and error forms are not ported.
import type { Ref } from "react";
import {
  type Insets,
  Pressable,
  type PressableProps,
  View,
} from "react-native";

import { Icon } from "@/components/ui/icon";
import { Popover } from "@/components/ui/popover";
import { Text } from "@/components/ui/text";
import type { IconFunctionComponent } from "@/icons/types";
import { cn } from "@/lib/utils";

// web: 1.5rem tall, 0.375rem radius, 0.375rem - 1px padding inside a 1px transparent border.
const PILL =
  "h-24 max-w-full shrink-0 flex-row items-center rounded-[6px] border border-transparent bg-background-tint-01 px-[5px]";
const PRESSABLE_PILL = cn(PILL, "active:bg-background-tint-00");
// web caps a truncated title at 160px.
const TRUNCATE_WIDTH = 160;
// Grows the 24pt tag to a 44pt touch target; the 2pt sides stay inside the 4pt gap of a TagList.
const TAG_HIT_SLOP: Insets = { top: 10, bottom: 10, left: 2, right: 2 };

interface TagProps extends Omit<PressableProps, "children" | "style"> {
  title: string;
  icon?: IconFunctionComponent;
  // Caps the title at 160px with an ellipsis.
  truncate?: boolean;
  // Opens on tap; on a button tag it is the accessibility hint.
  tooltip?: string;
  ref?: Ref<View>;
}

function Tag({
  title,
  icon,
  truncate = false,
  tooltip,
  onPress,
  accessibilityLabel,
  hitSlop,
  ref,
  ...rest
}: TagProps) {
  const body = (
    <>
      {icon ? (
        <View className="p-2">
          <Icon as={icon} size={12} className="text-text-03" />
        </View>
      ) : null}
      <Text
        font="secondary-action"
        color="text-03"
        maxLines={1}
        style={truncate ? { maxWidth: TRUNCATE_WIDTH } : undefined}
      >
        {title}
      </Text>
    </>
  );

  if (onPress) {
    return (
      <Pressable
        accessibilityRole="button"
        {...rest}
        ref={ref}
        // A popover trigger passes these through unset.
        accessibilityLabel={accessibilityLabel ?? title}
        hitSlop={hitSlop ?? TAG_HIT_SLOP}
        accessibilityHint={tooltip}
        className={PRESSABLE_PILL}
        onPress={onPress}
      >
        {body}
      </Pressable>
    );
  }
  const tip = tooltip ?? (truncate ? title : undefined);
  if (tip === undefined) {
    return (
      <View accessible accessibilityLabel={title} className={PILL}>
        {body}
      </View>
    );
  }
  return (
    <Popover>
      <Popover.Trigger
        accessibilityLabel={title}
        hitSlop={TAG_HIT_SLOP}
        className={PRESSABLE_PILL}
      >
        {body}
      </Popover.Trigger>
      <Popover.Content side="top" className="max-w-[280px]">
        <Text font="secondary-body" color="text-04">
          {tip}
        </Text>
      </Popover.Content>
    </Popover>
  );
}

export { Tag, type TagProps };
