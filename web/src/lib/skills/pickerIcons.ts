import type { IconFunctionComponent } from "@opal/types";
import { SvgSparkle } from "@opal/icons";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import type { PickerEntry } from "@/lib/skills/picker";

/** Icon for a picker entry: the integration's logo, or the generic skill mark.
 * Kept out of `picker.ts` so the data module stays free of view imports. */
export function pickerEntryIcon(entry: PickerEntry): IconFunctionComponent {
  switch (entry.kind) {
    case "integration":
      return integrationLogo(entry.integration);
    case "skill":
      return SvgSparkle;
  }
}
