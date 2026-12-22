"use client";

import { Card, Collapsible } from "@opal/components";
import { Content, Section } from "@opal/layouts";

interface AgentEditorSectionProps {
  title: string;
  description: string;
  /** The header folds the section. */
  collapsible?: boolean;
  /** The rows of the section, in one bordered card. */
  children: React.ReactNode;
  /** Content under the card, such as a card for each added integration. */
  after?: React.ReactNode;
}

/**
 * One section of the agent editor: a header with a title and a description,
 * over one bordered card. Every section of the editor uses it, so all of them
 * have the same header, card and gaps.
 */
export default function AgentEditorSection({
  title,
  description,
  collapsible = false,
  children,
  after,
}: AgentEditorSectionProps) {
  const body = (
    <Section gap={2} alignItems="stretch" height="auto">
      <Card border="solid" rounding={4}>
        <Section alignItems="stretch" height="auto">
          {children}
        </Section>
      </Card>
      {after}
    </Section>
  );

  if (collapsible) {
    return (
      <Collapsible title={title} description={description}>
        {body}
      </Collapsible>
    );
  }

  return (
    <Section gap={3} alignItems="stretch" height="auto">
      <Content
        font="main-content-emphasis"
        title={title}
        description={description}
      />
      {body}
    </Section>
  );
}
