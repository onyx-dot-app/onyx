import type { IconFunctionComponent } from "@opal/types";
import { SvgPlug } from "@opal/icons";
import type { MemberIntegration } from "@/lib/integrations/types";
import { integrationLogo } from "@/sections/integrations/integrationLogo";

/** The logo that Customize shows for the integration, else the generic
 * logo. */
export function taskIntegrationLogo(
  integration: { id: number },
  members: readonly MemberIntegration[] | undefined
): IconFunctionComponent {
  const member = members?.find((item) => item.id === integration.id);
  return member ? integrationLogo(member) : SvgPlug;
}
