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
import { SvgCheckCircle, SvgLogOut, SvgPlug } from "@opal/icons";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { loginPath } from "@/lib/auth/paths";
import { Logo } from "@/lib/app/components/Logo";
import { LOGOUT_DISABLED } from "@/lib/constants";
import { integrationInstallState } from "@/lib/customize/integrations";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import { isOAuthCallbackPath } from "@/lib/oauth/desktopCallback";
import { checkUserIsNoAuthUser, logout } from "@/lib/users/svc";
import { useUser } from "@/providers/UserProvider";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";

const LOGO_SIZE_PX = 44;
const DISMISSED_KEY = "onyx:required-gate-dismissed";
const ATTEMPT_KEY = "onyx:required-gate-attempt";

function readDismissed(userId: string): boolean {
  try {
    return window.sessionStorage.getItem(DISMISSED_KEY) === userId;
  } catch {
    return false;
  }
}

function storeDismissed(userId: string): void {
  try {
    window.sessionStorage.setItem(DISMISSED_KEY, userId);
  } catch {}
}

function readAttempt(userId: string): number | null {
  try {
    const [owner, id] = (
      window.sessionStorage.getItem(ATTEMPT_KEY) ?? ""
    ).split(":");
    return owner === userId && id ? Number(id) : null;
  } catch {
    return null;
  }
}

function storeAttempt(userId: string, integrationId: number | null): void {
  try {
    if (integrationId === null) window.sessionStorage.removeItem(ATTEMPT_KEY);
    else
      window.sessionStorage.setItem(ATTEMPT_KEY, `${userId}:${integrationId}`);
  } catch {}
}

interface RequiredIntegrationGateProps {
  /** The app. It is not rendered while the gate shows. */
  children: React.ReactNode;
}

/** Shows the Required integrations page in place of the app until the user
 * connects each one. */
export default function RequiredIntegrationGate({
  children,
}: RequiredIntegrationGateProps) {
  const { user } = useUser();
  const pathname = usePathname();
  const [showing, setShowing] = useState(false);
  const userId =
    !user || user.is_anonymous_user || checkUserIsNoAuthUser(user.id)
      ? null
      : user.id;
  // The OAuth callback must finish while the gate waits for it.
  const active = userId !== null && !isOAuthCallbackPath(pathname);
  // The app stays the second child, so the user that loads after the first
  // render does not mount it again.
  return (
    <>
      {active && (
        <GateForUser key={userId} userId={userId} onShowing={setShowing} />
      )}
      {!(active && showing) && children}
    </>
  );
}

interface GateForUserProps {
  userId: string;
  onShowing: (showing: boolean) => void;
}

function GateForUser({ userId, onShowing }: GateForUserProps) {
  const { isAdmin } = useUser();
  // A failed read shows no gate until data arrives; a failed refresh keeps
  // the last data.
  const { data } = useMemberIntegrations();
  const [trackedIds, setTrackedIds] = useState<number[]>([]);
  const [dismissed, setDismissed] = useState(() => readDismissed(userId));
  const [failedId, setFailedId] = useState(() => readAttempt(userId));

  const blockingIds = useMemo(
    () =>
      data === undefined
        ? []
        : data
            .filter(
              (integration) =>
                integrationInstallState(integration) === "requiredSignIn"
            )
            .map((integration) => integration.id),
    [data]
  );

  useEffect(() => {
    if (data !== undefined && blockingIds.length === 0)
      storeAttempt(userId, null);
  }, [data, blockingIds, userId]);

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
        (blockingIds.includes(id) || integration.status.state === "connected")
        ? [integration]
        : [];
    });
  }, [trackedIds, blockingIds, data]);

  const showing = !dismissed && rows.length > 0;
  // Before paint, so the app and the gate never show together.
  useLayoutEffect(() => {
    onShowing(showing);
    return () => onShowing(false);
  }, [showing, onShowing]);

  if (!showing) return null;

  function dismiss() {
    storeDismissed(userId);
    storeAttempt(userId, null);
    setDismissed(true);
  }

  return (
    <RequiredIntegrationGateView
      integrations={rows}
      canContinue={isAdmin || blockingIds.length === 0}
      isAdmin={isAdmin}
      onContinue={() => {
        if (isAdmin) dismiss();
        else setTrackedIds([]);
      }}
      failedName={
        failedId !== null && blockingIds.includes(failedId)
          ? (rows.find((row) => row.id === failedId)?.name ?? null)
          : null
      }
      onConnectFailed={setFailedId}
      onRedirect={(id) => storeAttempt(userId, id)}
      onSkip={dismiss}
    />
  );
}

interface RequiredIntegrationGateViewProps {
  integrations: MemberIntegration[];
  canContinue: boolean;
  isAdmin: boolean;
  failedName: string | null;
  onContinue: () => void;
  onConnectFailed: (integrationId: number) => void;
  onRedirect: (integrationId: number) => void;
  onSkip: () => void;
}

function RequiredIntegrationGateView({
  integrations,
  canContinue,
  isAdmin,
  failedName,
  onContinue,
  onConnectFailed,
  onRedirect,
  onSkip,
}: RequiredIntegrationGateViewProps) {
  const t = useTranslations("integrations.requiredGate");
  const navigation = useNavigation();
  const pathname = usePathname();
  const query = useSearchParams().toString();
  const returnPath = query ? `${pathname}?${query}` : pathname;
  const containerRef = useRef<HTMLElement>(null);
  const connectedCount = integrations.filter(
    (integration) => integration.status.state === "connected"
  ).length;

  const tookFocus = useRef(false);
  // The gate takes focus when it shows, because the app that held the focus
  // goes away. After that, a connected row loses its Connect button, so
  // focus moves to the next one, but never off an element the user is on.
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
                  <GateRow
                    integration={integration}
                    returnPath={returnPath}
                    onConnectFailed={() => onConnectFailed(integration.id)}
                    onRedirect={() => onRedirect(integration.id)}
                  />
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
            {failedName !== null && !canContinue && (
              <>
                <Text
                  as="p"
                  font="secondary-body"
                  color="text-03"
                  textPosition="text-center"
                >
                  {t("askAdmin", { name: failedName })}
                </Text>
                <Button width="full" prominence="secondary" onClick={onSkip}>
                  {t("skip")}
                </Button>
              </>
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
  onConnectFailed: () => void;
  onRedirect: () => void;
}

function GateRow({
  integration,
  returnPath,
  onConnectFailed,
  onRedirect,
}: GateRowProps) {
  const t = useTranslations("integrations.requiredGate");
  const connected = integration.status.state === "connected";
  const note = connected
    ? t("connected")
    : integration.status.state === "needs_reconnect"
      ? integration.status.reason
      : null;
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
        {note && (
          <ContentIndent font="main-content-emphasis">
            <Text
              as="p"
              font="secondary-body"
              color={connected ? "status-success-05" : "text-03"}
            >
              {note}
            </Text>
          </ContentIndent>
        )}
      </Section>
      {!connected && (
        <Section width="fit" height="fit" shrink={false}>
          <IntegrationConnectButton
            integration={integration}
            returnPath={returnPath}
            onConnectFailed={onConnectFailed}
            onRedirect={onRedirect}
          />
        </Section>
      )}
    </Section>
  );
}
