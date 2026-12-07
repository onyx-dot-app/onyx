"use client";

import { Card, IconContainer, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import {
  SvgBubbleText,
  SvgClock,
  SvgCpu,
  SvgInfo,
  SvgUsers,
} from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import PlaygroundLongTermLinks from "@/sections/auth/playground/PlaygroundLongTermLinks";
import { useTranslations } from "next-intl";

interface Fact {
  key: "trial" | "answers" | "people" | "models";
  icon: IconFunctionComponent;
}

const FACTS: Fact[] = [
  { key: "trial", icon: SvgClock },
  { key: "answers", icon: SvgBubbleText },
  { key: "people", icon: SvgUsers },
  { key: "models", icon: SvgCpu },
];

/** Second half of the sign-in card: what the playground gives, its limits and the long-term options. Hidden below lg. */
export default function PlaygroundAboutPanel() {
  const t = useTranslations("auth.playground.about");

  return (
    <Section
      alignItems="stretch"
      justifyContent="start"
      gap={6}
      padding={8}
      height="auto"
      className="hidden border-s border-border-01 bg-background-tint-02 lg:flex lg:flex-1"
    >
      <Section alignItems="start" gap={3} height="fit">
        <Text as="p" font="main-ui-action" color="text-04">
          {t("heading.title")}
        </Text>
        {FACTS.map(({ key, icon }) => (
          <Section
            key={key}
            flexDirection="row"
            justifyContent="start"
            gap={3}
            height="fit"
          >
            <Section width="fit" height="fit">
              <Card padding={1.5} rounding={2} border="solid">
                <IconContainer type="entity" icon={icon} />
              </Card>
            </Section>
            <Text font="main-ui-body" color="text-05">
              {t(`facts.${key}.text`)}
            </Text>
          </Section>
        ))}
      </Section>
      <Card padding={3} rounding={2} border="solid">
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="start"
          gap={2}
          height="fit"
        >
          <IconContainer size="secondary" icon={SvgInfo} />
          <Text as="p" font="secondary-body" color="text-04">
            {t("limits.text")}
          </Text>
        </Section>
      </Card>
      <Section height="fit" className="mt-auto">
        <PlaygroundLongTermLinks />
      </Section>
    </Section>
  );
}
