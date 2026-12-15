"use client";

import type { ReactNode } from "react";
import { Card } from "@opal/components";
import { Section } from "@opal/layouts";

export interface IntegrationSectionProps {
  /** The accessible name of the section. The fields say what it holds, so
   * it has no visible title. */
  title: string;
  children: ReactNode;
  /** Right-aligned controls under the body, such as the section's Save. */
  footer?: ReactNode;
}

/** The card frame that every integration section uses on create, on
 * Configuration and on the Customize page, so the sections line up. */
export default function IntegrationSection({
  title,
  children,
  footer,
}: IntegrationSectionProps) {
  return (
    <Card role="region" aria-label={title} padding={4}>
      <Section gap={4} alignItems="stretch" height="auto">
        {children}
        {footer && (
          <Section
            flexDirection="row"
            justifyContent="end"
            gap={2}
            height="auto"
          >
            {footer}
          </Section>
        )}
      </Section>
    </Card>
  );
}
