"use client";

import { Divider, MessageCard, Text } from "@opal/components";
import { AuthLayouts, Section } from "@opal/layouts";
import { SvgOnyxLogo } from "@opal/logos";
import { markdown } from "@opal/utils";
import MagicLinkSignIn from "@/app/auth/login/MagicLinkSignIn";
import { SignInButton } from "@/lib/auth/components";
import { useSendAuthRequiredMessage } from "@/lib/extension/hooks";
import { PLAYGROUND_TERMS_URL } from "@/lib/constants";
import PlaygroundLongTermLinks from "@/sections/auth/playground/PlaygroundLongTermLinks";
import { useTranslations } from "next-intl";

interface PlaygroundSignInFormProps {
  authUrl: string | null;
  nextUrl: string | null;
  /** The visitor just verified their email. */
  verified?: boolean;
  /** Sign-up: the person chose "start a new team". */
  startNewTeam?: boolean;
  defaultEmail?: string | null;
  /** Fields shown above the email link, such as the sign-up questions. */
  children?: React.ReactNode;
}

/** First half of the sign-in card: Google, the email link and the terms line. Below lg it also shows the facts and the long-term links. */
export default function PlaygroundSignInForm({
  authUrl,
  nextUrl,
  verified,
  startNewTeam,
  defaultEmail,
  children,
}: PlaygroundSignInFormProps) {
  const t = useTranslations("auth");
  useSendAuthRequiredMessage();

  return (
    <Section
      alignItems="stretch"
      gap={6}
      padding={8}
      height="auto"
      className="lg:flex-1"
    >
      {verified && (
        <MessageCard
          variant="success"
          title={t("login.verifiedMessage.title")}
        />
      )}
      <Section alignItems="start" gap={4} height="fit">
        <SvgOnyxLogo size={40} className="text-theme-primary-05" />
        <Section alignItems="start" gap={1} height="fit">
          <Text as="h1" font="heading-headline" color="text-05">
            {t("playground.heading.title")}
          </Text>
          <Text as="p" font="main-ui-muted" color="text-03">
            {t("playground.subtitle.text")}
          </Text>
          <Section alignItems="start" height="fit" className="lg:hidden">
            <Text as="p" font="secondary-body" color="text-03">
              {t("playground.factsLine.text")}
            </Text>
          </Section>
        </Section>
      </Section>
      <Section alignItems="stretch" gap={4} height="fit">
        {authUrl && <SignInButton authorizeUrl={authUrl} />}
        <AuthLayouts.OrSeparator title={t("login.orDivider.text")} />
        {children}
        <MagicLinkSignIn
          nextUrl={nextUrl}
          startNewTeam={startNewTeam}
          defaultEmail={defaultEmail}
        />
        <Text as="p" font="secondary-body" color="text-03">
          {markdown(t("playground.terms.text", { url: PLAYGROUND_TERMS_URL }))}
        </Text>
      </Section>
      <Section alignItems="stretch" gap={5} height="fit" className="lg:hidden">
        <Divider paddingParallel={0} />
        <PlaygroundLongTermLinks note={t("playground.longTerm.note.text")} />
      </Section>
    </Section>
  );
}
