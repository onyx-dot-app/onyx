"use client";

import { Fragment } from "react";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";

export interface KeyHint {
  /** The key's glyph, e.g. "↵", "⌫", "↑". */
  glyph: string;
  /** What the key does, e.g. "send now". */
  label: string;
}

/** A row of keyboard hints, such as "↵ send now · ⌫ remove": each key's glyph
 *  and what it does, with a dot between hints. */
export default function KeyHints({ hints }: { hints: readonly KeyHint[] }) {
  return (
    <Section
      flexDirection="row"
      alignItems="center"
      width="fit"
      height="fit"
      gap={0.125}
      className="shrink-0 whitespace-nowrap"
    >
      {hints.map((hint, index) => (
        <Fragment key={hint.glyph}>
          {index > 0 && (
            <Text font="secondary-body" color="text-02">
              ·
            </Text>
          )}
          {/* One text, so the glyph and the label share a baseline. */}
          <Text font="secondary-body" color="text-02">
            {`${hint.glyph}\u00a0${hint.label}`}
          </Text>
        </Fragment>
      ))}
    </Section>
  );
}
