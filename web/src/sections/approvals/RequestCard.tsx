"use client";

import { useState, type ReactNode } from "react";
import { CometEdge, Line, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { STEP_ICONS } from "@/lib/timeline/icons";

interface RequestCardProps {
  /** The header's title. */
  title: string | RichStr;
  /** What screen readers hear when the card shows. */
  announcement: string;
  /** The header's icon. Defaults to the running step's. */
  icon?: IconFunctionComponent;
  /** The title's line limit, as `Line` takes it; `null` wraps it.
   *  @default 1 */
  titleMaxLines?: number | null;
  /** At the header's end, e.g. a deadline or "1 of 3". */
  headerAside?: ReactNode;
  /** Whether the details show, for a card that controls its folding (an
   *  approval arrives folded and opens on an error). Unset, the card starts
   *  open and folds on a click. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** The card's body, under the header. */
  details: ReactNode;
  /** A summary in the footer, above its buttons. */
  footerSummary?: ReactNode;
  /** The footer's buttons, spread apart: the dismissal first, the primary
   *  last. */
  footer: ReactNode;
}

/**
 * A request that waits for the user, in the dock above the composer: an
 * approval, a question or a connection. Every kind has the same shell: a
 * tool card's `Line` header that folds the details, open at first, and a
 * footer with the buttons. Only the title, the details and the buttons
 * differ.
 */
export default function RequestCard({
  title,
  announcement,
  icon = STEP_ICONS.running,
  titleMaxLines = 1,
  headerAside,
  open: controlledOpen,
  onOpenChange,
  details,
  footerSummary,
  footer,
}: RequestCardProps) {
  const [uncontrolledOpen, setUncontrolledOpen] = useState(true);
  const isOpen = controlledOpen ?? uncontrolledOpen;
  const toggle = () => {
    setUncontrolledOpen(!isOpen);
    onOpenChange?.(!isOpen);
  };
  return (
    <div>
      {/* What screen readers hear when the card shows; the dock focuses it
          when this card replaces another (`data-request-title`). */}
      <div
        role="status"
        data-request-title=""
        tabIndex={-1}
        className="sr-only outline-none"
      >
        <Text as="p" font="main-ui-muted" color="text-04">
          {announcement}
        </Text>
      </div>
      <CometEdge>
        {/* The comet draws on this box, around the scrolling one. */}
        <div className="rounded-12 bg-background-neutral-00">
          {/* A long request scrolls inside the card's edge. */}
          <div className="max-h-[45dvh] overflow-y-auto rounded-12">
            {/* The header and the details are a tool card's `Line`. */}
            <Line
              icon={icon}
              title={title}
              maxLines={titleMaxLines}
              rightChildren={
                headerAside && (
                  <div className="px-(--padding-text-4)">{headerAside}</div>
                )
              }
              filled={false}
              onClick={toggle}
              bodyInset="title"
              expandable
              expanded={isOpen}
              expandedContent={
                // 0.5rem from the title and from the card's end, as the
                // footer's buttons sit: `Line` gives 0.25rem, this the rest.
                <Section
                  alignItems="stretch"
                  height="auto"
                  padding={[1, 1, 0, 0]}
                >
                  {details}
                </Section>
              }
            />
            {/* The footer starts where the title's text does: the card's
                padding and `Line`'s title inset, 2rem (the glyph's 2px
                inset aside). */}
            <Section
              gap={1}
              alignItems="stretch"
              height="auto"
              padding={[1, 2, 2, 8]}
            >
              {footerSummary}
              <Section
                flexDirection="row"
                justifyContent="between"
                gap={1}
                wrap
                height="auto"
              >
                {footer}
              </Section>
            </Section>
          </div>
        </div>
      </CometEdge>
    </div>
  );
}
