"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { FoldButton, MessageCard, ShadowDiv, Tag } from "@opal/components";
import { SvgUser } from "@opal/icons";
import { Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";

interface StrandedUsersCardProps {
  /** The users the change affects. */
  emails: string[];
  /** How many they are, in words. */
  title: string | RichStr;
  /** What the change does to them. */
  description: string | RichStr;
}

/**
 * The warning in a confirmation modal for a change that takes a way to sign
 * in from some users. It names how many, and shows them on request.
 */
export default function StrandedUsersCard({
  emails,
  title,
  description,
}: StrandedUsersCardProps) {
  const t = useTranslations(
    "admin.ssoProviders.modals.disableProvider.stranded"
  );
  const [open, setOpen] = useState(false);
  const foldLabel = t(open ? "hide" : "show");

  return (
    <MessageCard
      outerPadding={1}
      innerPadding={1}
      variant="warning"
      title={title}
      description={description}
      rightChildren={
        <FoldButton
          open={open}
          size="md"
          tooltip={foldLabel}
          aria-label={foldLabel}
          onClick={() => setOpen((current) => !current)}
        />
      }
      // Folded by default: the users show when the admin asks for them.
      bottomChildren={
        open ? (
          <ShadowDiv variant="mask" className="max-h-40">
            <Section
              flexDirection="row"
              justifyContent="start"
              alignItems="start"
              height="fit"
              gap={1}
              padding={1}
              wrap
            >
              {emails.map((email) => (
                <Tag key={email} icon={SvgUser} title={email} truncate />
              ))}
            </Section>
          </ShadowDiv>
        ) : undefined
      }
    />
  );
}
