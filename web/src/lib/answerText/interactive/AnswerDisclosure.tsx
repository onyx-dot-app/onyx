import type { ReactNode } from "react";
import { Collapsible, Text } from "@opal/components";
import { SvgChevronDown } from "@opal/icons";
import "./disclosure.css";

interface AnswerDisclosureProps {
  label: string;
  open: boolean;
  onOpenChange: (next: boolean) => void;
  children: ReactNode;
}

export function AnswerDisclosure({
  label,
  open,
  onOpenChange,
  children,
}: AnswerDisclosureProps) {
  return (
    <Collapsible.Root open={open} onOpenChange={onOpenChange}>
      <Collapsible.Trigger className="answer-question">
        <Text font="main-ui-action" wordWrap="wrap-anywhere">
          {label}
        </Text>
        <SvgChevronDown className="size-4 shrink-0" aria-hidden />
      </Collapsible.Trigger>
      <Collapsible.Content>
        <div className="answer-explanation">{children}</div>
      </Collapsible.Content>
    </Collapsible.Root>
  );
}
