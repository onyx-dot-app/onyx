"use client";

import { Text } from "@opal/components";
import type {
  IntegrationStateReason,
  MemberIntegrationState,
  PluginNeedState,
} from "@onyx-ai/shared/api";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";

interface MemberReasonTextProps {
  access: {
    state: MemberIntegrationState | PluginNeedState;
    reason?: IntegrationStateReason | null;
    message?: string | null;
    /** The user manages the integration: a setup that is not finished is
     * theirs to finish, so the line says what it needs. */
    can_manage?: boolean;
  };
}

/** The member reason line of an integration in its one colour, or nothing
 * when the user has no reason to read. */
export default function MemberReasonText({ access }: MemberReasonTextProps) {
  const stateCopy = useIntegrationStateCopy();
  const reason =
    access.can_manage && stateCopy.needsSetup(access)
      ? stateCopy.setupReason(access.reason)
      : stateCopy.memberReason(access);
  if (reason === null) return null;
  return (
    <Text
      as="p"
      font="secondary-body"
      color={stateCopy.memberReasonColor(access.reason ?? null)}
    >
      {reason}
    </Text>
  );
}
