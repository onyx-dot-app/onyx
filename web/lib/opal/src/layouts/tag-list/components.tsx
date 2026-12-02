"use client";

import { useState } from "react";
import type { IconFunctionComponent } from "@opal/types";
import { Popover, Tag, type TagItem } from "@opal/components";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/** A tag that opens its `details` in a popover on click, tap or key press. */
interface TagListItem extends TagItem {
  details?: React.ReactNode;
}

interface TagListBaseProps {
  /**
   * Collapse items beyond this count into a "+N" tag whose tooltip names
   * the hidden entries. A click on it shows them all.
   */
  maxVisible?: number;

  /** Icon on the "+N" overflow tag. */
  overflowIcon?: IconFunctionComponent;
}

/** Items open details or have a remove button, never both. */
type TagListProps = TagListBaseProps &
  (
    | {
        /** Tags to render, in order. */
        items: TagListItem[];
        onRemove?: never;
      }
    | {
        items: (TagItem & { details?: never })[];
        /** Renders a remove button on every item tag. */
        onRemove: (id: string) => void;
      }
  );

// ---------------------------------------------------------------------------
// TagList
// ---------------------------------------------------------------------------

// A popover trigger is a button tag; the popover opens on the trigger's click.
function openOnTrigger() {}

/**
 * Wrap-flowing row of Tags outside an input, for any labelled list. All
 * items show by default. `maxVisible` collapses the rest into a "+N" tag.
 */
function TagList({ maxVisible, overflowIcon, ...props }: TagListProps) {
  const items: TagListItem[] = props.items;
  const [expanded, setExpanded] = useState(false);
  const limit = expanded ? undefined : maxVisible;
  const visible = limit === undefined ? items : items.slice(0, limit);
  const hidden = limit === undefined ? [] : items.slice(limit);

  return (
    <div className="flex w-full flex-wrap items-center gap-1">
      {visible.map((item) =>
        item.details === undefined ? (
          <Tag
            key={item.id}
            icon={item.icon}
            title={item.label}
            error={item.error}
            truncate
            onRemove={
              props.onRemove ? () => props.onRemove?.(item.id) : undefined
            }
          />
        ) : (
          <Popover key={item.id}>
            <Popover.Trigger asChild>
              <Tag
                icon={item.icon}
                title={item.label}
                error={item.error}
                truncate
                onClick={openOnTrigger}
              />
            </Popover.Trigger>
            <Popover.Content align="start" width={60} padding={3} gap={1}>
              {item.details}
            </Popover.Content>
          </Popover>
        )
      )}
      {hidden.length > 0 && (
        <Tag
          icon={overflowIcon}
          title={`+${hidden.length}`}
          tooltip={hidden.map((item) => item.label).join(", ")}
          onClick={() => setExpanded(true)}
        />
      )}
    </div>
  );
}

export { TagList, type TagListItem, type TagListProps };
