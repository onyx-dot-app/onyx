import type { IconFunctionComponent } from "@opal/types";
import { appType, getAppTypeLogo } from "@/lib/integrations/registry";
import type { MemberIntegration } from "@/lib/integrations/types";
import { integrationLogo } from "@/sections/integrations/integrationLogo";

/** The logo that Customize shows for the integration, else the logo of its
 * app type. */
export function taskIntegrationLogo(
  integration: { id: number; app_type: string | null },
  members: readonly MemberIntegration[] | undefined
): IconFunctionComponent {
  const member = members?.find((item) => item.id === integration.id);
  return member
    ? integrationLogo(member)
    : getAppTypeLogo(appType(integration.app_type));
}
