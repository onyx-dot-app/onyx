"use client";

import { Children, isValidElement, type ReactNode } from "react";
import { Badge, Divider, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";

interface CustomizeGroupProps {
  title: string | RichStr;
  children: ReactNode;
}

/** A titled group of list rows with its row count, as on the Agents and
 * Scheduled pages. It renders nothing without rows. */
export default function CustomizeGroup({
  title,
  children,
}: CustomizeGroupProps) {
  const rows = Children.toArray(children);
  if (rows.length === 0) return null;
  return (
    <Section
      gap={1}
      alignItems="stretch"
      height="auto"
      role="region"
      aria-label={typeof title === "string" ? title : title.raw}
    >
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        height="auto"
        gap={0.5}
      >
        <Text font="main-ui-action" color="text-04">
          {title}
        </Text>
        <Badge title={String(rows.length)} />
      </Section>
      <Section gap={0} alignItems="stretch" height="auto">
        {/* Each wrapper takes its row's key, so filtering does not remount
            the rows that stay. */}
        {rows.map((row, index) => (
          <Section
            key={isValidElement(row) && row.key !== null ? row.key : index}
            gap={0}
            height="auto"
          >
            {index > 0 && (
              <Divider paddingParallel={0} paddingPerpendicular={0} />
            )}
            {row}
          </Section>
        ))}
      </Section>
    </Section>
  );
}
