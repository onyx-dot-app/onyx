"use client";

import { useState } from "react";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import type { PageRequestsReview } from "@onyx-ai/shared/api";
import {
  Button,
  MessageCard,
  Modal,
  RowAction,
  Text,
  useModal,
} from "@opal/components";
import { SvgPlug, SvgUser, SvgUsers } from "@opal/icons";
import { Section, toast } from "@opal/layouts";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import {
  useHostedPageRoleLabel,
  usePageRequestStopText,
} from "@/lib/hostedPages/hooks";
import {
  hostedPageShareKey,
  hostedPageShareName,
  turnOnHostedPageRequests,
  type HostedPageShare,
} from "@/lib/hostedPages/svc";
import { SWR_KEYS } from "@/lib/swr-keys";
import PageRequestList from "@/sections/hosted-pages/PageRequestList";
import { ShareAccessTable } from "@/sections/modals/ShareAccessTable";

interface PageRequestsReviewModalProps {
  artifactId: string;
  /** Called after the data requests are on. */
  onTurnedOn: () => void;
}

/** What the new owner of a hosted page reviews before the owner's login
 * reads data for it: the shares with their roles, and what the page reads.
 * Mount it in a `useCreateModal` `Provider`, outside the page's SWR cache. */
export default function PageRequestsReviewModal({
  artifactId,
  onTurnedOn,
}: PageRequestsReviewModalProps) {
  const t = useTranslations("chat.hostedPage.reviewModal");
  const roleLabel = useHostedPageRoleLabel();
  const stopText = usePageRequestStopText();
  const modal = useModal();
  const {
    data: review,
    error,
    mutate,
  } = useSWR<PageRequestsReview, Error>(
    SWR_KEYS.hostedPageRequests(artifactId),
    errorHandlingFetcher,
    { revalidateOnFocus: false }
  );
  const [turningOn, setTurningOn] = useState(false);
  const [refused, setRefused] = useState(false);

  async function turnOn(version: number) {
    setTurningOn(true);
    setRefused(false);
    try {
      const after = await turnOnHostedPageRequests(artifactId, version);
      await mutate(after, { revalidate: false });
      if (after.waits_for_owner) {
        setRefused(true);
        return;
      }
      toast.success(t("turnedOn"));
      modal.toggle(false);
      onTurnedOn();
    } catch (cause) {
      toast.error(fetchErrorDetail(cause) ?? t("turnOnError"));
      // A newer version can have another list: the owner reviews that one.
      void mutate();
    } finally {
      setTurningOn(false);
    }
  }

  const shares: HostedPageShare[] = review
    ? [...review.shares.users, ...review.shares.groups]
    : [];

  return (
    <Modal
      open={modal.isOpen}
      onOpenChange={(open) => {
        if (!turningOn) modal.toggle(open);
      }}
    >
      <Modal.Content width="md" maxHeight="80dvh">
        <Modal.Header
          icon={SvgPlug}
          title={t("title")}
          description={t("description")}
          onClose={turningOn ? undefined : () => modal.toggle(false)}
        />
        <Modal.Body padding={4}>
          {!review ? (
            <Text as="p" color="text-03" font="secondary-body">
              {error
                ? (fetchErrorDetail(error) ?? t("loadError"))
                : t("loading")}
            </Text>
          ) : (
            <Section gap={1.5} height="auto" alignItems="stretch">
              <Text as="p" font="main-ui-action">
                {t("shares.label")}
              </Text>
              {shares.length === 0 ? (
                <Text as="p" color="text-03" font="secondary-body">
                  {t("shares.none")}
                </Text>
              ) : (
                <ShareAccessTable
                  label={t("shares.label")}
                  rows={shares.map((share) => ({
                    id: hostedPageShareKey(share),
                    name: hostedPageShareName(share),
                    icon: "user_id" in share ? SvgUser : SvgUsers,
                    trailing: <RowAction>{roleLabel(share.role)}</RowAction>,
                  }))}
                />
              )}
              <Text as="p" font="main-ui-action">
                {t("requests.label")}
              </Text>
              <PageRequestList
                label={t("requests.label")}
                requests={review.requests.map((request) => ({
                  ...request,
                  // The owner's own approval is what this dialog gives.
                  note:
                    request.cause === null || request.cause === "owner_changed"
                      ? undefined
                      : stopText(request.cause),
                }))}
              />
              {refused && (
                <MessageCard
                  variant="error"
                  role="alert"
                  outerPadding={1}
                  innerPadding={1}
                  title={t("notTurnedOn.title")}
                  description={t("notTurnedOn.description")}
                />
              )}
            </Section>
          )}
        </Modal.Body>
        <Modal.Footer>
          <Button
            prominence="secondary"
            disabled={turningOn}
            onClick={() => modal.toggle(false)}
          >
            {t("cancelButton.label")}
          </Button>
          <Button
            disabled={!review?.waits_for_owner || turningOn}
            onClick={() => review && void turnOn(review.version)}
          >
            {t("turnOnButton.label")}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
