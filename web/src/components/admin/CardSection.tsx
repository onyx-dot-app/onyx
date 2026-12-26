import { cn } from "@opal/utils";

export interface CardSectionProps {
  className?: string;
  children?: React.ReactNode;
}

export default function CardSection({ children, className }: CardSectionProps) {
  return (
    <div
      className={cn(
        "p-6 bg-background-neutral-00 rounded-16 border",
        className
      )}
    >
      {children}
    </div>
  );
}
