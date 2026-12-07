"use client";

import { IconContainer, SelectCard, Text } from "@opal/components";
import { ContentAction, Section } from "@opal/layouts";
import { SvgArrowUpRight, SvgOrganization, SvgServer } from "@opal/icons";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { markdown } from "@opal/utils";
import {
  CONTACT_SALES_URL,
  DOCS_EDITIONS_URL,
  DOCS_SELF_HOST_URL,
} from "@/lib/constants";
import { openExternalLink } from "@/lib/search/utils";
import { useTranslations } from "next-intl";

interface LongTermLink {
  key: "selfHost" | "company";
  icon: IconFunctionComponent;
  href: string;
}

const LONG_TERM_LINKS: LongTermLink[] = [
  { key: "selfHost", icon: SvgServer, href: DOCS_SELF_HOST_URL },
  { key: "company", icon: SvgOrganization, href: CONTACT_SALES_URL },
];

interface PlaygroundLongTermLinksProps {
  /** A line under the title. */
  note?: string | RichStr;
}

/** "Need Onyx long term?": the ways to run Onyx after the trial. */
export default function PlaygroundLongTermLinks({
  note,
}: PlaygroundLongTermLinksProps) {
  const t = useTranslations("auth.playground.longTerm");

  return (
    <Section alignItems="stretch" gap={2} height="fit">
      <Text as="p" font="main-ui-action" color="text-04">
        {t("heading.title")}
      </Text>
      {note && (
        <Text as="p" font="secondary-body" color="text-03">
          {note}
        </Text>
      )}
      {LONG_TERM_LINKS.map(({ key, icon, href }) => (
        <SelectCard
          key={key}
          state="empty"
          padding={2}
          rounding={3}
          role="link"
          onClick={() => openExternalLink(href)}
        >
          <ContentAction
            font="main-ui-action"
            icon={icon}
            title={t(`${key}.title`)}
            description={t(`${key}.description`)}
            padding={1}
            rightChildren={
              <IconContainer size="secondary" icon={SvgArrowUpRight} />
            }
          />
        </SelectCard>
      ))}
      <Text as="p" font="secondary-body" color="text-03">
        {markdown(t("compare.text", { url: DOCS_EDITIONS_URL }))}
      </Text>
    </Section>
  );
}
