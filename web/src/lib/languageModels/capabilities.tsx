"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { Badge, type BadgeProps } from "@opal/components";
import { ContentIndent, Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";

/**
 * What a model or provider can do. Voice is two capabilities, one for each
 * direction: `stt` (speech to text) and `tts` (text to speech).
 */
export type Capability =
  | "chat"
  | "vision"
  | "image"
  | "decision"
  | "stt"
  | "tts";

/** The capabilities a provider's models are filtered by. */
export type ModelCapability = Capability;

/** The order capabilities are listed in, as a model row's tags read. */
export const CAPABILITY_ORDER: readonly Capability[] = [
  "chat",
  "vision",
  "image",
  "decision",
  "stt",
  "tts",
];

/** A capability badge's props, for a `tag` or `badge` slot: a grey tag whose
 *  label is the capability's key under `common.badges.capabilities`. */
export function useCapabilityBadge(capability: Capability): BadgeProps {
  const t = useTranslations("common.badges.capabilities");
  return useMemo(
    // Grey, so the blue default-role badges stand out beside them.
    () => ({ title: t(capability), color: "default", size: 4 }),
    [t, capability]
  );
}

export interface CapabilityBadgeProps {
  capability: Capability;
  tooltip?: string | RichStr;
}

/** A capability badge on its own. */
export function CapabilityBadge({ capability, tooltip }: CapabilityBadgeProps) {
  return <Badge {...useCapabilityBadge(capability)} tooltip={tooltip} />;
}

export interface CapabilityBadgesProps {
  capabilities: readonly Capability[];
}

/** Capability badges in a row, in the usual order, for a description slot
 *  (`richNodes`), such as a model picker row's. */
export function CapabilityBadges({ capabilities }: CapabilityBadgesProps) {
  const ordered = CAPABILITY_ORDER.filter((capability) =>
    capabilities.includes(capability)
  );
  if (ordered.length === 0) return null;
  return (
    <Section
      flexDirection="row"
      justifyContent="start"
      width="fit"
      height="fit"
      gap={0.25}
      wrap
    >
      {ordered.map((capability) => (
        <CapabilityBadge key={capability} capability={capability} />
      ))}
    </Section>
  );
}

export interface CapabilityTagsProps {
  badges: BadgeProps[];
}

/** A model row's capability tags, on their own line under its title. */
export function CapabilityTags({ badges }: CapabilityTagsProps) {
  if (badges.length === 0) return null;
  return (
    <ContentIndent font="main-ui-action">
      <Section
        flexDirection="row"
        justifyContent="start"
        height="auto"
        gap={0.25}
        wrap
      >
        {badges.map((badge) => (
          <Badge key={String(badge.title)} {...badge} />
        ))}
      </Section>
    </ContentIndent>
  );
}
