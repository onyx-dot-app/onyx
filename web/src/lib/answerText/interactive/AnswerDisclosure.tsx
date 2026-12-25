import type { ReactNode } from "react";
import { Collapsible, Text } from "@opal/components";
import { SvgChevronDown } from "@opal/icons";
import "./disclosure.css";

interface AnswerDisclosureProps {
  label: string;
  index?: number;
  open: boolean;
  onOpenChange: (next: boolean) => void;
  children: ReactNode;
}

export function AnswerDisclosure({
  label,
  index,
  open,
  onOpenChange,
  children,
}: AnswerDisclosureProps) {
  return (
    <Collapsible.Root open={open} onOpenChange={onOpenChange}>
      <Collapsible.Trigger className="answer-question">
        {index !== undefined && (
          <span className="answer-index font-secondary-action" aria-hidden>
            {index + 1}
          </span>
        )}
        <Text font="main-ui-action" wordWrap="wrap-anywhere">
          {index === undefined ? label : label.replace(/^\d+[.)]\s+/, "")}
        </Text>
        <SvgChevronDown className="size-4 shrink-0" aria-hidden />
      </Collapsible.Trigger>
      <Collapsible.Content>
        <div className="answer-explanation">{children}</div>
      </Collapsible.Content>
    </Collapsible.Root>
  );
}
