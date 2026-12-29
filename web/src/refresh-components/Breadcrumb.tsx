import React from "react";
import { Section } from "@opal/layouts";
import { Button, Text } from "@opal/components";
import { SvgChevronRight } from "@opal/icons";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import type { RichStr } from "@opal/types";

export interface BreadcrumbItem {
  id: string | number;
  label: string | RichStr;
}

export interface BreadcrumbProps {
  /** The full path. The first item is the root and always shows. */
  items: BreadcrumbItem[];
  /** Called with the index into `items` of the clicked segment. */
  onNavigate: (index: number) => void;
  /**
   * Segments after the root that show before the middle collapses to "...";
   * at least 2, so the last segment always shows. @default 3
   */
  maxVisibleSegments?: number;
}

/**
 * A navigation path. Every segment but the last is a link. When the path
 * below the root is longer than `maxVisibleSegments`, the middle collapses
 * to "...".
 */
export default function Breadcrumb({
  items,
  onNavigate,
  maxVisibleSegments = 3,
}: BreadcrumbProps) {
  const root = items[0];
  if (!root) return null;

  const maxVisible = Math.max(2, Math.floor(maxVisibleSegments));
  const tail = items.slice(1);
  const shouldCollapse = tail.length > maxVisible;
  const collapsedCount = shouldCollapse ? tail.length - maxVisible + 1 : 0;
  const lastIndex = items.length - 1;

  // The last segment takes the free space and truncates; the rest keep size.
  const renderSegment = (item: BreadcrumbItem, index: number) =>
    index === lastIndex ? (
      <Section grow={1} alignItems="stretch" height="auto">
        <Text
          as="p"
          color="text-03"
          maxLines={1}
          title={toPlainString(item.label)}
          aria-current="page"
        >
          {item.label}
        </Text>
      </Section>
    ) : (
      <Button prominence="tertiary" onClick={() => onNavigate(index)}>
        {item.label}
      </Button>
    );

  return (
    <Section
      flexDirection="row"
      justifyContent="start"
      alignItems="center"
      gap={1}
      height="auto"
    >
      {renderSegment(root, 0)}

      {shouldCollapse && (
        <>
          <SvgChevronRight size={12} className="shrink-0 stroke-text-04" />
          <Text color="text-03" font="secondary-body">
            ...
          </Text>
        </>
      )}

      {tail.slice(collapsedCount).map((item, visibleIndex) => {
        const index = 1 + collapsedCount + visibleIndex;
        return (
          <React.Fragment key={item.id}>
            <SvgChevronRight size={12} className="shrink-0 stroke-text-04" />
            {renderSegment(item, index)}
          </React.Fragment>
        );
      })}
    </Section>
  );
}
