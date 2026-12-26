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
import type { IconProps } from "@opal/types";

/** The mark at the size of the greeting's icon box: an uploaded logo sets
 *  its own height, so it takes the size, not the slot's class. */
function GreetingLogo(props: IconProps) {
  return <Logo {...props} size={32} />;
}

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
      <Section
        data-testid="incognito-intro"
        dir="auto"
        alignItems="start"
        width="fit"
      >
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
      <Section
        data-testid="onyx-logo"
        dir="auto"
        alignItems="start"
        width="fit"
      >
        <Content
          orientation="stacked"
          font="heading-headline"
          icon={GreetingLogo}
          title={greeting}
        />
      </Section>
    );
  } else if (agent) {
    content = (
      <Section
        data-testid="agent-name-display"
        dir="auto"
        alignItems="start"
        width="fit"
      >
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
    // The title sits on the chat's content rail, 0.75rem in from the
    // composer's edge, and shares a line with the model buttons, which sit
    // 4px inside their row.
    <FrostedDiv
      data-testid="chat-intro"
      className="flex flex-col items-center justify-center gap-3 w-full max-w-(--app-page-main-content-width) ps-3 py-1"
    >
      {content}
    </FrostedDiv>
  );
}
