"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import type {
  PageRequestReview,
  PageRequestsReview,
} from "@onyx-ai/shared/api";
import { Button, Collapsible, Modal } from "@opal/components";
import { SvgPlug } from "@opal/icons";
import { Content, ContentAction, Section, toast } from "@opal/layouts";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { usePageRequestStopText } from "@/lib/hostedPages/hooks";
import {
  canConnectAnApp,
  waitsForItsApp,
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

// A page picks when the question shows, so Allow takes no press that the
// page timed for it.
const ALLOW_ARMS_AFTER_MS = 1000;

/** The requests of one app, in the list's order. The user gets only the
 * names of the other requests: `hidden` holds those of apps that the user
 * has no access to, and `gone` those whose action is gone. */
interface AppRequests {
  id: number | "hidden" | "gone";
  name: string | null;
  requests: PageRequestReview[];
}

function byApp(requests: readonly PageRequestReview[]): AppRequests[] {
  const apps = new Map<AppRequests["id"], AppRequests>();
  for (const request of requests) {
    const id =
      request.integration_id ??
      (request.cause === "no_access" ? "hidden" : "gone");
    const app = apps.get(id) ?? { id, name: request.app, requests: [] };
    app.requests.push(request);
    apps.set(id, app);
  }
  return [...apps.values()];
}

interface AppRowProps {
  app: AppRequests;
  /** The same app in the user's own list. Undefined: the list did not load
   * yet, or the app left it. */
  member: MemberIntegration | undefined;
  /** Shows the requests unfolded, for a list that the user answers. */
  unfolded: boolean;
  onConnected: () => void;
}

function AppRow({ app, member, unfolded, onConnected }: AppRowProps) {
  const t = useTranslations("chat.hostedPage.requestsAccess");
  const stateCopy = useIntegrationStateCopy();
  const stopText = usePageRequestStopText();
  const returnPath = useReturnPath();
  const count = t("app.requests", { count: app.requests.length });
  if (typeof app.id !== "number")
    return (
      <ContentAction
        icon={SvgPlug}
        title={t(app.id === "hidden" ? "app.noAccess" : "app.gone")}
        description={count}
        rightChildren={
          app.id === "hidden" && (
            <MemberReasonText
              access={{ state: "not_available", reason: "no_access" }}
            />
          )
        }
      />
    );
  // Apps choose these names.
  const name = stripBidiControls(app.name ?? "");
  return (
    <Collapsible.Root defaultOpen={unfolded}>
      <Collapsible.Header
        name={name}
        foldLabel={count}
        rightChildren={
          member && (
            <IntegrationConnectButton
              integration={member}
              returnPath={returnPath}
              onConnected={onConnected}
              size="sm"
              prominence="primary"
            />
          )
        }
      >
        <Content
          icon={member ? integrationLogo(member) : SvgPlug}
          title={name}
          titleMaxLines={1}
          description={member && stateCopy.memberLabel(member.access.state)}
        />
      </Collapsible.Header>
      <Collapsible.Content paddingTop={2}>
        <PageRequestList
          label={t("app.requestsLabel", { name })}
          requests={app.requests.map((request) => ({
            ...request,
            // The app's own row says what Connect can fix.
            note:
              request.cause === null || waitsForItsApp(request)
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
 * login. Mount it outside the page's own SWR cache, so a connect updates
 * the app's list of integrations. */
export default function PageRequestsAccessModal({
  ask,
}: PageRequestsAccessModalProps) {
  const t = useTranslations("chat.hostedPage.requestsAccess");
  const { mutate } = useSWRConfig();
  const { data: members } = useMemberIntegrations();
  const [review, setReview] = useState(ask.review);
  const [saving, setSaving] = useState(false);
  // The digest of the list that Allow takes a press for. A list that shows
  // in its place starts the wait again.
  const [armedFor, setArmedFor] = useState<string | null>(null);
  const copy = review.approved ? "connect" : "allow";
  const shownHash = review.approval_hash;

  useEffect(() => {
    const timer = window.setTimeout(
      () => setArmedFor(shownHash),
      ALLOW_ARMS_AFTER_MS
    );
    return () => window.clearTimeout(timer);
  }, [shownHash]);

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
      await show(
        approveHostedPageRequests(ask.artifactId, review.approval_hash)
      );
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
                key={app.id}
                app={app}
                member={members?.find((item) => item.id === app.id)}
                unfolded={!ask.review.approved}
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
            <Button
              disabled={saving || armedFor !== shownHash}
              onClick={() => void allow()}
            >
              {t("allowButton.label")}
            </Button>
          )}
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
