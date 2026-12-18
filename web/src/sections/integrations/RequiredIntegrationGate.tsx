"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Card, Divider, Text } from "@opal/components";
import {
  AuthLayouts,
  Content,
  ContentIndent,
  Section,
  toast,
} from "@opal/layouts";
import { SvgCheckCircle, SvgLogOut, SvgPlug, SvgSettings } from "@opal/icons";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { loginPath } from "@/lib/auth/paths";
import { Logo } from "@/lib/app/components/Logo";
import { LOGOUT_DISABLED } from "@/lib/constants";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { connectStep } from "@/lib/integrations/connect";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import { isOAuthCallbackPath } from "@/lib/oauth/desktopCallback";
import { checkUserIsNoAuthUser, logout } from "@/lib/users/svc";
import { useUser } from "@/providers/UserProvider";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import MemberReasonText from "@/sections/integrations/MemberReasonText";

const LOGO_SIZE_PX = 44;
interface RequiredIntegrationGateProps {
  /** The app. It is not rendered while the gate shows. */
  children: React.ReactNode;
  /** Off for pages that the gate does not cover, such as the admin panel.
   *  @default true */
  enabled?: boolean;
}

/** Shows the Required integrations page in place of the app until the user
 * connects each one. */
export default function RequiredIntegrationGate({
  children,
  enabled = true,
}: RequiredIntegrationGateProps) {
  const { user } = useUser();
  const pathname = usePathname();
  const [showing, setShowing] = useState(false);
  const userId =
    !user || user.is_anonymous_user || checkUserIsNoAuthUser(user.id)
      ? null
      : user.id;
  // The OAuth callback must finish while the gate waits for it.
  const active = enabled && userId !== null && !isOAuthCallbackPath(pathname);
  // The app stays the second child, so the user that loads after the first
  // render does not mount it again.
  return (
    <>
      {active && <GateForUser key={userId} onShowing={setShowing} />}
      {!(active && showing) && children}
    </>
  );
}

interface GateForUserProps {
  onShowing: (showing: boolean) => void;
}

function GateForUser({ onShowing }: GateForUserProps) {
  const { isAdmin } = useUser();
  // A failed read shows no gate until data arrives; a failed refresh keeps
  // the last data.
  const { data } = useMemberIntegrations();
  const [trackedIds, setTrackedIds] = useState<number[]>([]);

  const blockingIds = useMemo(
    () =>
      data === undefined
        ? []
        : data
            .filter(
              // Connect cannot fix every row, so only those block.
              (integration) =>
                integration.access.required &&
                integration.access.state === "not_connected" &&
                connectStep(integration) !== null
            )
            .map((integration) => integration.id),
    [data]
  );

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- remembers blockers reported by the server until the user continues
  useEffect(() => {
    setTrackedIds((current) => {
      const added = blockingIds.filter((id) => !current.includes(id));
      return added.length === 0 ? current : [...current, ...added];
    });
  }, [blockingIds]);

  const rows = useMemo(() => {
    const ids = [
      ...trackedIds,
      ...blockingIds.filter((id) => !trackedIds.includes(id)),
    ];
    const byId = new Map((data ?? []).map((item) => [item.id, item]));
    return ids.flatMap((id) => {
      const integration = byId.get(id);
      return integration &&
        (blockingIds.includes(id) || integration.access.state === "connected")
        ? [integration]
        : [];
    });
  }, [trackedIds, blockingIds, data]);

  const showing = rows.length > 0;
  // Before paint, so the app and the gate never show together.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reports to the parent before paint whether the gate covers the app, and clears it on unmount
  useLayoutEffect(() => {
    onShowing(showing);
    return () => onShowing(false);
  }, [showing, onShowing]);

  if (!showing) return null;

  return (
    <RequiredIntegrationGateView
      integrations={rows}
      canContinue={blockingIds.length === 0}
      isAdmin={isAdmin}
      onContinue={() => setTrackedIds([])}
    />
  );
}

interface RequiredIntegrationGateViewProps {
  integrations: MemberIntegration[];
  canContinue: boolean;
  isAdmin: boolean;
  onContinue: () => void;
}

function RequiredIntegrationGateView({
  integrations,
  canContinue,
  isAdmin,
  onContinue,
}: RequiredIntegrationGateViewProps) {
  const t = useTranslations("integrations.requiredGate");
  const navigation = useNavigation();
  const pathname = usePathname();
  const query = useSearchParams().toString();
  const returnPath = query ? `${pathname}?${query}` : pathname;
  const containerRef = useRef<HTMLElement>(null);
  const connectedCount = integrations.filter(
    (integration) => integration.access.state === "connected"
  ).length;

  const tookFocus = useRef(false);
  // The gate takes focus when it shows, because the app that held the focus
  // goes away. After that, a connected row loses its Connect button, so
  // focus moves to the next one, but never off an element the user is on.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- moves DOM focus into the gate when it shows and to the next Connect button when a row connects
  useEffect(() => {
    const active = document.activeElement;
    if (tookFocus.current && active && active !== document.body) return;
    tookFocus.current = true;
    containerRef.current
      ?.querySelector<HTMLButtonElement>("button:not([disabled])")
      ?.focus();
  }, [connectedCount]);

  async function signOut() {
    try {
      const response = await logout();
      if (!response.ok) {
        toast.error(t("signOutFailed"));
        return;
      }
      navigation.go(loginPath({ next: returnPath, autoRedirectToSso: false }));
    } catch {
      toast.error(t("signOutFailed"));
    }
  }

  return (
    <main ref={containerRef} aria-label={t("title")}>
      <AuthLayouts.Root>
        <Section height="fit" gap={6} padding={4} className="max-w-[34rem]">
          <Section height="fit" gap={3}>
            <Logo size={LOGO_SIZE_PX} />
            <Text
              as="h1"
              font="heading-headline"
              color="text-05"
              textPosition="text-center"
            >
              {t("title")}
            </Text>
            <Text
              as="p"
              font="main-ui-body"
              color="text-03"
              textPosition="text-center"
            >
              {isAdmin ? t("adminDescription") : t("description")}
            </Text>
          </Section>
          <Card padding={2} border="solid">
            <Section height="fit" gap={0} alignItems="stretch">
              {integrations.map((integration, index) => (
                <Section key={integration.id} height="fit" gap={0}>
                  {index > 0 && <Divider paddingParallel={2} />}
                  <GateRow integration={integration} returnPath={returnPath} />
                </Section>
              ))}
            </Section>
          </Card>
          <Section height="fit" gap={2} alignItems="stretch">
            <Text
              as="p"
              font="secondary-body"
              color="text-03"
              textPosition="text-center"
            >
              {t("progress", {
                connected: connectedCount,
                total: integrations.length,
              })}
            </Text>
            <Button width="full" disabled={!canContinue} onClick={onContinue}>
              {t("continue")}
            </Button>
            {isAdmin && (
              <Button
                width="full"
                prominence="secondary"
                icon={SvgSettings}
                href={ADMIN_ROUTES.INTEGRATIONS.path}
              >
                {t("adminPanel")}
              </Button>
            )}
            {!LOGOUT_DISABLED && (
              <Button
                width="full"
                prominence="tertiary"
                icon={SvgLogOut}
                onClick={() => void signOut()}
              >
                {t("signOut")}
              </Button>
            )}
          </Section>
        </Section>
      </AuthLayouts.Root>
    </main>
  );
}

interface GateRowProps {
  integration: MemberIntegration;
  returnPath: string;
}

function GateRow({ integration, returnPath }: GateRowProps) {
  const stateCopy = useIntegrationStateCopy();
  const connected = integration.access.state === "connected";
  return (
    <Section
      role="group"
      aria-label={integration.name}
      flexDirection="row"
      justifyContent="between"
      alignItems="center"
      height="fit"
      gap={3}
      padding={2}
    >
      <Section height="fit" gap={0.5} alignItems="start" grow={1}>
        <Content
          font="main-content-emphasis"
          icon={connected ? SvgCheckCircle : SvgPlug}
          color={connected ? "success" : "default"}
          title={integration.name}
          description={integration.description ?? undefined}
        />
        {connected ? (
          <ContentIndent font="main-content-emphasis">
            <Text as="p" font="secondary-body" color="status-success-05">
              {stateCopy.memberLabel("connected")}
            </Text>
          </ContentIndent>
        ) : (
          stateCopy.memberReason(integration.access) !== null && (
            <ContentIndent font="main-content-emphasis">
              <MemberReasonText access={integration.access} />
            </ContentIndent>
          )
        )}
      </Section>
      {!connected && (
        <Section width="fit" height="fit" shrink={false}>
          <IntegrationConnectButton
            integration={integration}
            returnPath={returnPath}
            hideReason
          />
        </Section>
      )}
    </Section>
  );
}
