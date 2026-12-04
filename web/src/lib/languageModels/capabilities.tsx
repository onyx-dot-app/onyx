"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { Badge, Text, type BadgeProps } from "@opal/components";
import { ContentIndent, Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";

// Every capability a model or provider can have, with its badge. Model lists,
// provider cards and model filters all read from here.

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

export interface DefaultCapabilitiesProps {
  /** The lead-in, e.g. "Contains default models for:". */
  label: string | RichStr;
  capabilities: Capability[];
}

/**
 * The line under a provider card's or model row's description that names
 * the capabilities it holds a default for. Renders nothing without one.
 */
export function DefaultCapabilities({
  label,
  capabilities,
}: DefaultCapabilitiesProps) {
  if (capabilities.length === 0) return null;
  const ordered = CAPABILITY_ORDER.filter((capability) =>
    capabilities.includes(capability)
  );
  return (
    <ContentIndent font="main-ui-action">
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        width="fit"
        height="fit"
        gap={1}
        wrap
      >
        <Text font="secondary-body" color="text-03">
          {label}
        </Text>
        {ordered.map((capability) => (
          <CapabilityBadge key={capability} capability={capability} />
        ))}
      </Section>
    </ContentIndent>
  );
}
