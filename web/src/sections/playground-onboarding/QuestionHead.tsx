"use client";

import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { BlockingScreenTitle } from "@/layouts/BlockingScreen";

interface QuestionHeadProps {
  title: string;
  /** Why we ask, or what happens next. */
  description: string;
}

/** A step's question, which also names the onboarding screen. */
export default function QuestionHead({
  title,
  description,
}: QuestionHeadProps) {
  return (
    <Section alignItems="start" gap={1} height="fit">
      <BlockingScreenTitle>
        <Text as="h1" font="heading-headline" color="text-05">
          {title}
        </Text>
      </BlockingScreenTitle>
      <Text as="p" font="main-ui-muted" color="text-03">
        {description}
      </Text>
    </Section>
  );
}
