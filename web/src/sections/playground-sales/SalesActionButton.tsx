import { Button } from "@opal/components";
import type { SalesAction } from "@/lib/playground-sales/types";

export interface SalesActionButtonProps {
  action: SalesAction;
}

/** The control on a card or a banner that opens the Talk to sales panel. */
export default function SalesActionButton({ action }: SalesActionButtonProps) {
  return (
    <Button
      icon={action.icon}
      prominence="secondary"
      size="sm"
      onClick={action.onClick}
    >
      {action.label}
    </Button>
  );
}
