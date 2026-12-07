"use client";

import { Card } from "@opal/components";
import { AuthLayouts, Section } from "@opal/layouts";
import PlaygroundAboutPanel from "@/sections/auth/playground/PlaygroundAboutPanel";

interface PlaygroundSignInCardProps {
  /** The sign-in form, shown as the first half of the card. */
  children: React.ReactNode;
}

/** The playground sign-in page: one card with the form beside the about panel. Below lg only the form shows. */
export default function PlaygroundSignInCard({
  children,
}: PlaygroundSignInCardProps) {
  return (
    <AuthLayouts.Root>
      <Section padding={4} height="auto">
        <Card
          padding={0}
          rounding={4}
          border="solid"
          shadow="lg"
          className="max-w-md lg:max-w-[56rem]"
        >
          <Section alignItems="stretch" gap={0} className="lg:flex-row">
            {children}
            <PlaygroundAboutPanel />
          </Section>
        </Card>
      </Section>
    </AuthLayouts.Root>
  );
}
