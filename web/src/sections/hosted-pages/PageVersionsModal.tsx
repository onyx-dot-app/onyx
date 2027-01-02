"use client";

import * as Dialog from "@radix-ui/react-dialog";
import useSWR from "swr";
import { useLocale, useTranslations } from "next-intl";
import type {
  HostedPageVersion,
  PaginatedReturnHostedPageVersion,
} from "@onyx-ai/shared/api";
import {
  Button,
  LineItemButton,
  Modal,
  Tag,
  Text,
  useModal,
} from "@opal/components";
import { SvgX } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useOpalStrings } from "@opal/strings";
import { timeAgo } from "@opal/time";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

interface PageVersionsModalProps {
  artifactId: string;
  /** The artifact's name, for the header. */
  name: string;
  /** A restore runs now, so no other one starts. */
  restoring: boolean;
  /** The owner picked a version to look at. */
  onView: (version: HostedPageVersion) => void;
  onRestore: (version: number) => void;
}

/** The versions that an artifact keeps, newest first, for its owner. Mount it in a
 * `useCreateModal` `Provider`. It reads the list each time it opens. */
export default function PageVersionsModal({
  artifactId,
  name,
  restoring,
  onView,
  onRestore,
}: PageVersionsModalProps) {
  const t = useTranslations("chat.hostedPage.versionHistory");
  const strings = useOpalStrings();
  const locale = useLocale();
  const modal = useModal();
  const { data, error } = useSWR<PaginatedReturnHostedPageVersion, Error>(
    modal.isOpen ? SWR_KEYS.hostedPageVersions(artifactId) : null,
    errorHandlingFetcher,
    { revalidateOnFocus: false, shouldRetryOnError: false }
  );

  return (
    <Modal open={modal.isOpen} onOpenChange={modal.toggle}>
      <Modal.Content
        width="sm"
        maxHeight="80dvh"
        // No change waits in the dialog, so one Escape closes it.
        preventAccidentalClose={false}
      >
        <Dialog.Title className="sr-only">{t("title")}</Dialog.Title>
        <Section
          flexDirection="row"
          alignItems="center"
          gap={1}
          padding={[3, 3, 1, 4]}
          height="auto"
        >
          <Section grow={1} alignItems="start" gap={0} height="auto">
            <Text as="p" font="main-content-body" maxLines={1} overflowTooltip>
              {name}
            </Text>
            <Text as="p" color="text-03" font="secondary-body">
              {t("title")}
            </Text>
          </Section>
          <Button
            aria-label={strings.close}
            tooltip={strings.close}
            icon={SvgX}
            prominence="tertiary"
            size="md"
            onClick={() => modal.toggle(false)}
          />
        </Section>
        <Modal.Body twoTone={false} padding={2} gap={2} alignItems="stretch">
          {!data ? (
            <Section height="auto" padding={6}>
              <Text as="p" color="text-03" font="secondary-body">
                {error
                  ? (fetchErrorDetail(error) ?? t("loadError"))
                  : t("loading")}
              </Text>
            </Section>
          ) : (
            <Section
              role="list"
              aria-label={t("title")}
              gap={1}
              padding={[0, 0, 2, 0]}
              height="auto"
              alignItems="stretch"
            >
              {data.items.map((version) => (
                <div key={version.version} role="listitem">
                  <LineItemButton
                    title={t("version", { number: version.version })}
                    description={[
                      version.published_by_email,
                      timeAgo(version.created_at, locale),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                    descriptionMaxLines={1}
                    onClick={() => onView(version)}
                    rightChildren={
                      version.current ? (
                        <Tag title={t("current")} />
                      ) : (
                        <Button
                          prominence="secondary"
                          size="md"
                          disabled={restoring}
                          onClick={() => onRestore(version.version)}
                        >
                          {t("restoreButton.label")}
                        </Button>
                      )
                    }
                  />
                </div>
              ))}
            </Section>
          )}
        </Modal.Body>
      </Modal.Content>
    </Modal>
  );
}
