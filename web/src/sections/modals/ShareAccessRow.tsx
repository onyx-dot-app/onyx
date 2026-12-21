"use client";

import { useMemo } from "react";

import { Card, IconContainer, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";

interface PermissionColumnsProps {
  install?: React.ReactNode;
  rightChildren?: React.ReactNode;
  trailing?: React.ReactNode;
}

// A fixed 10rem permission column, so every row's permission label starts at
// the same x, plus the far-right slot.
function PermissionColumns({
  install,
  rightChildren,
  trailing,
}: PermissionColumnsProps) {
  return (
    <Section
      flexDirection="row"
      alignItems="center"
      width="auto"
      height="auto"
      gap={0}
      shrink={false}
    >
      {install !== undefined && (
        // Right-aligned, so a short setting sits beside the permission.
        <Section
          flexDirection="row"
          justifyContent="end"
          alignItems="center"
          width={11}
          height="auto"
        >
          {install}
        </Section>
      )}
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        width={10}
        height="auto"
      >
        {rightChildren}
      </Section>
      <Section width={2} height="auto" alignItems="end">
        {trailing}
      </Section>
    </Section>
  );
}
export interface ShareAccessRowProps {
  icon: IconFunctionComponent;
  /**
   * Initials in a user avatar circle, from `getUserInitials`. Null shows the
   * avatar's person glyph; omitted → the bare icon.
   */
  avatarInitials?: string | null;
  /** Icon rendered inside a dark avatar circle (groups, service accounts) */
  avatarIcon?: IconFunctionComponent;
  title?: string | RichStr;
  /** Replaces the title text (e.g. the scope dropdown trigger) */
  titleSlot?: React.ReactNode;
  description?: string | RichStr;
  rightChildren?: React.ReactNode;
  /** Far-right slot past the permission column (e.g. the owner swap icon) */
  trailing?: React.ReactNode;
  /** A group's install setting, in a column before the permission. Null
   * keeps the empty column so rows line up; left out, there is none. */
  install?: React.ReactNode;
}

export function ShareAccessRow({
  icon,
  avatarInitials,
  avatarIcon,
  title,
  titleSlot,
  description,
  rightChildren,
  trailing,
  install,
}: ShareAccessRowProps) {
  // Stable identity: a fresh function each render makes IconContainer remount
  // the icon subtree instead of updating it.
  const LeadingIcon: IconFunctionComponent = useMemo(
    () =>
      avatarInitials !== undefined
        ? function ShareRowAvatar() {
            return <IconContainer avatar="user" initials={avatarInitials} />;
          }
        : avatarIcon
          ? function ShareRowAvatarIcon() {
              return <IconContainer avatar="icon" icon={avatarIcon} />;
            }
          : icon,
    [avatarInitials, avatarIcon, icon]
  );

  return (
    <Card color="transparent" rounding={3} padding={0.5}>
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="center"
        height="auto"
        gap={2}
        padding={0.5}
      >
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="center"
          height="auto"
          gap={2}
          grow={1}
          className="min-w-0"
        >
          <IconContainer icon={LeadingIcon} />
          <Section
            alignItems="stretch"
            height="auto"
            gap={0}
            className="min-w-0"
          >
            {titleSlot ? (
              // A dropdown trigger keeps its own width.
              <Section alignItems="start" height="auto">
                {titleSlot}
              </Section>
            ) : (
              <Text
                font="main-ui-action"
                color="text-04"
                maxLines={1}
                overflowTooltip
              >
                {title}
              </Text>
            )}
            {description && (
              <div className={titleSlot ? "ps-2" : undefined}>
                <Text
                  as="p"
                  font="secondary-body"
                  color="text-03"
                  wordWrap="wrap-anywhere"
                >
                  {description}
                </Text>
              </div>
            )}
          </Section>
        </Section>
        <PermissionColumns
          install={install}
          rightChildren={rightChildren}
          trailing={trailing}
        />
      </Section>
    </Card>
  );
}
