import type { ReactNode } from "react";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";

interface PreviewSectionProps {
  title: string | RichStr;
  children: ReactNode;
}

export default function PreviewSection({
  title,
  children,
}: PreviewSectionProps) {
  return (
    <Section gap={1} alignItems="stretch" height="auto">
      <Text as="p" font="main-ui-action" color="text-04">
        {title}
      </Text>
      {children}
    </Section>
  );
}
