"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import type {
  PageRequestReview,
  PageRequestsReview,
} from "@onyx-ai/shared/api";
import { Button, Collapsible, Modal } from "@opal/components";
import { SvgPlug } from "@opal/icons";
import { Content, Section, toast } from "@opal/layouts";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { usePageRequestStopText } from "@/lib/hostedPages/hooks";
import {
  canConnectAnApp,
  type PageRequestsAsk,
} from "@/lib/hostedPages/requests";
import { approveHostedPageRequests } from "@/lib/hostedPages/svc";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import { useReturnPath } from "@/lib/scheduledTasks/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import PageRequestList from "@/sections/hosted-pages/PageRequestList";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import MemberReasonText from "@/sections/integrations/MemberReasonText";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";

/** The requests of one app, in the list's order. `id` is null for the
 * requests whose action is gone. */
interface AppRequests {
  id: number | null;
  name: string | null;
  requests: PageRequestReview[];
}

function byApp(requests: readonly PageRequestReview[]): AppRequests[] {
  const apps = new Map<number | null, AppRequests>();
  for (const request of requests) {
    const app = apps.get(request.integration_id) ?? {
      id: request.integration_id,
      name: request.app,
      requests: [],
    };
    app.requests.push(request);
    apps.set(app.id, app);
  }
  return [...apps.values()];
}

// The app's own row says these, with Connect or the reason.
const APP_CAUSES: readonly PageRequestReview["cause"][] = [
  "not_connected",
  "no_access",
];

interface AppRowProps {
  app: AppRequests;
  /** The same app in the user's own list. Undefined: the user has no access
   * to it, or the list did not load yet. */
  member: MemberIntegration | undefined;
  membersLoaded: boolean;
  onConnected: () => void;
}

function AppRow({ app, member, membersLoaded, onConnected }: AppRowProps) {
  const t = useTranslations("chat.hostedPage.requestsAccess");
  const stateCopy = useIntegrationStateCopy();
  const stopText = usePageRequestStopText();
  const returnPath = useReturnPath();
  // Apps choose these names.
  const name = app.name === null ? t("app.gone") : stripBidiControls(app.name);
  const state =
    member?.access.state ?? (membersLoaded ? "not_available" : undefined);
  return (
    <Collapsible.Root>
      <Collapsible.Header
        name={name}
        foldLabel={t("app.requests", { count: app.requests.length })}
        rightChildren={
          member ? (
            <IntegrationConnectButton
              integration={member}
              returnPath={returnPath}
              onConnected={onConnected}
              size="sm"
              prominence="primary"
            />
          ) : (
            membersLoaded &&
            app.id !== null && (
              <MemberReasonText
                access={{ state: "not_available", reason: "no_access" }}
              />
            )
          )
        }
      >
        <Content
          icon={member ? integrationLogo(member) : SvgPlug}
          title={name}
          titleMaxLines={1}
          description={
            app.id === null || state === undefined
              ? undefined
              : stateCopy.memberLabel(state)
          }
        />
      </Collapsible.Header>
      <Collapsible.Content paddingTop={2}>
        <PageRequestList
          label={t("app.requestsLabel", { name })}
          requests={app.requests.map((request) => ({
            ...request,
            note:
              request.cause === null || APP_CAUSES.includes(request.cause)
                ? undefined
                : stopText(request.cause),
          }))}
        />
      </Collapsible.Content>
    </Collapsible.Root>
  );
}

interface PageRequestsAccessModalProps {
  /** The open question, from `usePageData`. */
  ask: PageRequestsAsk;
}

/** What a user answers before a hosted page reads data on the user's own
 * login: each app that the page reads with its requests, Connect for an app
 * that needs it, and Allow for the list. Skip leaves the page without the
 * data that the user did not allow or connect. Mount it outside the page's
 * own SWR cache, so a connect updates the app's list of integrations. */
export default function PageRequestsAccessModal({
  ask,
}: PageRequestsAccessModalProps) {
  const t = useTranslations("chat.hostedPage.requestsAccess");
  const { mutate } = useSWRConfig();
  const { data: members } = useMemberIntegrations();
  const [review, setReview] = useState(ask.review);
  const [saving, setSaving] = useState(false);
  const copy = review.approved ? "connect" : "allow";

  /** Shows the review as it is now, and ends the question once the user
   * allowed the list and Connect can fix no more of it. */
  async function show(next: Promise<PageRequestsReview>) {
    const [after, list] = await Promise.all([
      next,
      mutate<MemberIntegration[]>(SWR_KEYS.integrations),
    ]);
    setReview(after);
    if (after.approved && !canConnectAnApp(after, list ?? [])) ask.done();
  }

  function readAgain(): Promise<void> {
    return show(
      errorHandlingFetcher<PageRequestsReview>(
        SWR_KEYS.hostedPageRequests(ask.artifactId)
      )
    ).catch(() => undefined);
  }

  async function allow() {
    setSaving(true);
    try {
      await show(approveHostedPageRequests(ask.artifactId, review.list_hash));
    } catch (error) {
      toast.error(fetchErrorDetail(error) ?? t("allowError"));
      // The page can have another list now: the user reviews that one.
      await readAgain();
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open
      onOpenChange={(open) => {
        if (!open && !saving) ask.done();
      }}
    >
      <Modal.Content width="sm" maxHeight="80dvh">
        <Modal.Header
          icon={SvgPlug}
          title={t(`${copy}.title`)}
          description={t(`${copy}.description`)}
          onClose={saving ? undefined : ask.done}
        />
        <Modal.Body padding={4}>
          <Section gap={1} height="auto" alignItems="stretch">
            {byApp(review.requests).map((app) => (
              <AppRow
                key={app.id ?? "gone"}
                app={app}
                member={members?.find((item) => item.id === app.id)}
                membersLoaded={members !== undefined}
                onConnected={() => void readAgain()}
              />
            ))}
          </Section>
        </Modal.Body>
        <Modal.Footer>
          <Button prominence="secondary" disabled={saving} onClick={ask.done}>
            {t("skipButton.label")}
          </Button>
          {!review.approved && (
            <Button disabled={saving} onClick={() => void allow()}>
              {t("allowButton.label")}
            </Button>
          )}
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
