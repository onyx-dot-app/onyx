// RN port of Opal TagList (web/lib/opal/src/layouts/tag-list/): a wrap-flowing row of Tags for
// any labelled list. An item with `details` is a button tag that opens them in a Popover.
// `maxVisible` collapses the rest into a "+N" tag; a tap on it shows them all.
import { type ReactNode, useState } from "react";
import { View } from "react-native";

import { Popover } from "@/components/ui/popover";
import { Tag } from "@/components/ui/tag";
import type { IconFunctionComponent } from "@/icons/types";

interface TagListItem {
  id: string;
  label: string;
  icon?: IconFunctionComponent;
  details?: ReactNode;
}

interface TagListProps {
  items: TagListItem[];
  maxVisible?: number;
}

// The trigger opens the popover; the press handler makes the tag a button.
function openOnTrigger() {}

function TagList({ items, maxVisible }: TagListProps) {
  const [expanded, setExpanded] = useState(false);
  const limit = expanded ? undefined : maxVisible;
  const visible = limit === undefined ? items : items.slice(0, limit);
  const hidden = limit === undefined ? [] : items.slice(limit);
  const hiddenLabels = hidden.map((item) => item.label).join(", ");

  return (
    <View className="w-full flex-row flex-wrap items-center gap-4">
      {visible.map((item) =>
        item.details === undefined ? (
          <Tag key={item.id} title={item.label} icon={item.icon} truncate />
        ) : (
          <Popover key={item.id}>
            <Popover.Trigger asChild>
              <Tag
                title={item.label}
                icon={item.icon}
                truncate
                onPress={openOnTrigger}
              />
            </Popover.Trigger>
            <Popover.Content side="top" align="start" className="max-w-[280px]">
              {item.details}
            </Popover.Content>
          </Popover>
        ),
      )}
      {hidden.length > 0 ? (
        <Tag
          title={`+${hidden.length}`}
          tooltip={hiddenLabels}
          accessibilityLabel={`Show ${hidden.length} more: ${hiddenLabels}`}
          onPress={() => setExpanded(true)}
        />
      ) : null}
    </View>
  );
}

export { TagList, type TagListItem, type TagListProps };
