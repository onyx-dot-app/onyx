"use client";

import type { ReactNode } from "react";
import { Card, Text } from "@opal/components";
import { Section } from "@opal/layouts";

interface LibraryNoticeProps {
  text: string;
  action: ReactNode;
}

/** A line above a page's content about what it shows, with one action. */
export function LibraryNotice({ text, action }: LibraryNoticeProps) {
  return (
    <Card padding={2} border="solid" color="transparent">
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="center"
        height="auto"
        gap={2}
      >
        <div className="ps-2">
          <Text font="main-ui-body" color="text-04">
            {text}
          </Text>
        </div>
        {action}
      </Section>
    </Card>
  );
}
