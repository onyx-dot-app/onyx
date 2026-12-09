import { Button, type ButtonProps } from "@opal/components";
import type { SalesAction } from "@/lib/playground-sales/types";

export interface SalesActionButtonProps {
  action: SalesAction;
  prominence?: "primary" | "secondary";
  size?: "sm" | "md" | "lg";
  width?: ButtonProps["width"];
}

/** The control on a card, a banner or a dialog that opens the Talk to sales
 * panel. */
export default function SalesActionButton({
  action,
  prominence = "secondary",
  size = "md",
  width,
}: SalesActionButtonProps) {
  return (
    <Button
      icon={action.icon}
      prominence={prominence}
      size={size}
      width={width}
      onClick={action.onClick}
    >
      {action.label}
    </Button>
  );
}
