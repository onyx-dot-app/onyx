"use client";

import { Content, Section } from "@opal/layouts";
import { Logo } from "@/lib/app/components";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { MinimalAgent } from "@/lib/agents/types";
import { useState, useEffect } from "react";
import { useSettings } from "@/lib/settings/hooks";
import FrostedDiv from "@/refresh-components/FrostedDiv";
import { SvgEyeClosed } from "@opal/icons";
import { useIncognito } from "@/providers/IncognitoProvider";
import { useTranslations } from "next-intl";

export interface WelcomeMessageProps {
  agent?: MinimalAgent;
  isDefaultAgent: boolean;
}

export default function WelcomeMessage({
  agent,
  isDefaultAgent,
}: WelcomeMessageProps) {
  const t = useTranslations("chat.welcome");
  const settings = useSettings();

  // Use a stable default for SSR, then randomize on client after hydration
  const [greeting, setGreeting] = useState(t("greeting.helpText"));

  useEffect(() => {
    if (settings.enterprise?.custom_greeting_message) {
      setGreeting(settings.enterprise.custom_greeting_message);
    } else {
      setGreeting(
        Math.random() < 0.5 ? t("greeting.helpText") : t("greeting.startText")
      );
    }
  }, [settings.enterprise?.custom_greeting_message, t]);

  const { incognitoEnabled } = useIncognito();

  // The icon box and the title are one headline line (36px) each, so the
  // greeting lines up with the model selector's buttons beside it.
  let content: React.ReactNode = null;

  if (incognitoEnabled) {
    content = (
      <Section data-testid="incognito-intro" alignItems="start" width="fit">
        <Content
          orientation="stacked"
          font="heading-headline"
          icon={SvgEyeClosed}
          title={t("incognito.title")}
        />
      </Section>
    );
  } else if (isDefaultAgent) {
    content = (
      <Section data-testid="onyx-logo" alignItems="start" width="fit">
        <Content
          orientation="stacked"
          font="heading-headline"
          icon={Logo}
          title={greeting}
        />
      </Section>
    );
  } else if (agent) {
    content = (
      <Section data-testid="agent-name-display" alignItems="start" width="fit">
        <Content
          orientation="stacked"
          font="heading-headline"
          icon={(props) => <AgentAvatar agent={agent} {...props} size={36} />}
          enlargedIcon
          title={agent.name}
        />
      </Section>
    );
  }

  // if we aren't using the default agent, we need to wait for the agent info to load
  // before rendering
  if (!content) return null;

  return (
    <FrostedDiv
      data-testid="chat-intro"
      className="flex flex-col items-center justify-center gap-3 w-full max-w-(--app-page-main-content-width)"
    >
      {content}
    </FrostedDiv>
  );
}
