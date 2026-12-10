"use client";

import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { TextLoader } from "@opal/loaders";
import type { RichStr } from "@opal/types";
import { BlockingScreenTitle } from "@/layouts/BlockingScreen";

interface QuestionHeadProps {
  title: string | RichStr;
  /** Why we ask, or what happens next. */
  description: string | RichStr;
  /** Shimmers the description while something runs. */
  loading?: boolean;
}

/** A step's question, which also names the onboarding screen. */
export default function QuestionHead({
  title,
  description,
  loading = false,
}: QuestionHeadProps) {
  return (
    <Section alignItems="start" gap={1} height="fit">
      <BlockingScreenTitle>
        <Text as="h1" font="heading-headline" color="text-05">
          {title}
        </Text>
      </BlockingScreenTitle>
      {loading ? (
        <TextLoader font="main-ui-muted">{description}</TextLoader>
      ) : (
        <Text as="p" font="main-ui-muted" color="text-03">
          {description}
        </Text>
      )}
    </Section>
  );
}
