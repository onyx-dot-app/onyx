"use client";

import React, { useEffect, useRef } from "react";
import { Card } from "@opal/components";
import { Section } from "@opal/layouts";
import { ProfileFields } from "@/lib/users/components";

/** The profile step: the same Full Name, Nickname and Role rows as account
 *  settings. Every field is optional. */
const NameStep = React.memo(function NameStep() {
  const cardRef = useRef<HTMLDivElement>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- focuses the first profile input after the onboarding step mounts
  useEffect(() => {
    cardRef.current?.querySelector("input")?.focus();
  }, []);

  return (
    <Card
      ref={cardRef}
      border="solid"
      padding={3}
      rounding={4}
      role="group"
      aria-label="onboarding-name-step"
    >
      <Section alignItems="stretch" gap={1} height="fit">
        <ProfileFields />
      </Section>
    </Card>
  );
});
NameStep.displayName = "NameStep";

export default NameStep;
