import type { ReactNode } from "react";
import { Section } from "@opal/layouts";

interface OutputPanelLayoutProps {
  tabStrip: ReactNode;
  toolbar?: ReactNode;
  notices?: ReactNode;
  headerControlWidth?: number;
  "data-testid"?: string;
  children: ReactNode;
}

/**
 * The frame of an output panel such as the chat's right panel. A tab strip header, a toolbar, then the active tab's content.
 */
export function OutputPanelLayout({
  tabStrip,
  toolbar,
  notices,
  headerControlWidth = 0,
  "data-testid": testId,
  children,
}: OutputPanelLayoutProps) {
  return (
    <Section
      gap={0}
      justifyContent="start"
      alignItems="stretch"
      className="min-w-0"
      data-testid={testId}
    >
      <Section
        flexDirection="row"
        justifyContent="start"
        gap={0}
        height={3.25}
        className="shrink-0"
      >
        <div
          className="min-w-0 flex-1 ps-3"
          style={{ paddingInlineEnd: headerControlWidth }}
        >
          {tabStrip}
        </div>
      </Section>
      {toolbar}
      {notices}
      <div className="relative min-h-0 flex-1 overflow-hidden">{children}</div>
    </Section>
  );
}
