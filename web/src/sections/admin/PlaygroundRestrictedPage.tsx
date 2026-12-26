"use client";

import { MessageCard, ReadOnlyRegion } from "@opal/components";
import { SvgLock } from "@opal/icons";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { usePlaygroundRestriction } from "@/lib/playground/hooks";
import type { PlaygroundRestrictedFeature } from "@/lib/playground/types";
import type { RichStr } from "@opal/types";
import type { SalesAction } from "@/lib/playground-sales/types";
import SalesActionButton from "@/sections/playground-sales/SalesActionButton";

export interface PlaygroundRestrictedPageProps {
  /** The page's feature key. `undefined` renders the children as they are. */
  featureKey: PlaygroundRestrictedFeature | undefined;
  children: React.ReactNode;
}

/**
 * An admin page the playground restricts: the page stays on screen but
 * nothing on it can be used, under one notice that says why and hands off to
 * sales. The region is inert, so no editor or popup can open from it.
 * Off the playground, and for a feature that is not restricted, the
 * children render as they are.
 *
 * This is the plain version. The visual pass from the trial-states design
 * replaces this one component.
 */
export default function PlaygroundRestrictedPage({
  featureKey,
  children,
}: PlaygroundRestrictedPageProps) {
  const { known, restricted, title, description, action } =
    usePlaygroundRestriction(featureKey);
  // A page with a feature key waits for the settings: it must not be live
  // before the page knows it is restricted, and not after a failed request
  // either. The settings request retries on its own.
  if (featureKey !== undefined && !known) {
    return (
      <Section padding={8}>
        <IconLoader className="h-6 w-6" />
      </Section>
    );
  }
  if (!restricted) return <>{children}</>;

  return (
    <Section
      justifyContent="start"
      alignItems="stretch"
      gap={0}
      height="auto"
      data-testid="playground-restricted-page"
    >
      <Section padding={4} height="auto">
        <PlaygroundRestrictedNotice
          title={title}
          description={description}
          action={action}
        />
      </Section>
      <ReadOnlyRegion>{children}</ReadOnlyRegion>
    </Section>
  );
}

export interface PlaygroundRestrictedNoticeProps {
  title: string | RichStr;
  description: string | RichStr;
  /** Opens the Talk to sales panel, for an admin. */
  action?: SalesAction | null;
}

/** Why a feature is locked on the playground, with the way to sales. A
 * restricted page shows it above the page; a restricted section shows it in
 * place of its content. */
export function PlaygroundRestrictedNotice({
  title,
  description,
  action,
}: PlaygroundRestrictedNoticeProps) {
  return (
    <MessageCard
      icon={SvgLock}
      title={title}
      description={description}
      rightChildren={action && <SalesActionButton action={action} size="sm" />}
    />
  );
}
