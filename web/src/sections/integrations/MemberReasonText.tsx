"use client";

import { Text } from "@opal/components";
import type { IntegrationAccess } from "@/lib/integrations/types";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";

interface MemberReasonTextProps {
  access: Pick<IntegrationAccess, "state" | "reason"> & {
    message?: string | null;
  };
}

/** The member reason line of an integration in its one colour, or nothing
 * when the user has no reason to read. */
export default function MemberReasonText({ access }: MemberReasonTextProps) {
  const stateCopy = useIntegrationStateCopy();
  const reason = stateCopy.memberReason(access);
  if (reason === null) return null;
  return (
    <Text
      as="p"
      font="secondary-body"
      color={stateCopy.memberReasonColor(access.reason)}
    >
      {reason}
    </Text>
  );
}
