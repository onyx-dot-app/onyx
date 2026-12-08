"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR from "swr";
import { Button, Card, InputSwitch, Modal, Text } from "@opal/components";
import {
  Content,
  IllustrationContent,
  KeyValue,
  Section,
  toast,
} from "@opal/layouts";
import { LineLoader } from "@opal/loaders";
import { SvgColumn, SvgExternalLink, SvgRevert } from "@opal/icons";
import SvgEmpty from "@opal/illustrations/empty";
import SvgNoResult from "@opal/illustrations/no-result";
import { useNavigation } from "@opal/navigation";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import { routeWithQuery } from "@/lib/routes";
import { isComparableFile, loadVersionText } from "@/lib/library/fileKind";
import { revalidateLibrary } from "@/lib/library/hooks";
import { libraryFileHref } from "@/lib/library/paths";
import { restoreVersion, updateFile } from "@/lib/library/svc";
import type { LibraryFileDetail, LibraryVersion } from "@/lib/library/types";
import { DiffBody } from "@/lib/timeline/components/bodies/DiffBody";
import { useLibraryTimeAgo } from "@/sections/library/LibraryCards";

interface FileDetailsProps {
  detail: LibraryFileDetail;
  // A trashed file: Searchable cannot change
  readOnly: boolean;
}

export function FileDetails({ detail, readOnly }: FileDetailsProps) {
  const { file } = detail;
  const t = useTranslations("library");
  const ago = useLibraryTimeAgo();
  const format = useFormatter();
  const formatBytes = useFormatBytes();
  const navigation = useNavigation();
  const [searchable, setSearchable] = useState(file.searchable);
  const when = (time: string) =>
    format.dateTime(new Date(time), {
      dateStyle: "medium",
      timeStyle: "short",
    });
  // The first version: when the file was made
  const created = detail.versions.at(-1);
  const location = detail.breadcrumb
    .map((crumb, index) => (index === 0 ? t("breadcrumb.root") : crumb.name))
    .join(" / ");

  return (
    <Section gap={3} alignItems="stretch" height="auto" padding={1}>
      <KeyValue label={t("file.details.location")} value={location} />
      <KeyValue
        label={t("file.details.modified")}
        value={ago(file.updated_at)}
      />
      {created && (
        <KeyValue
          label={t("file.details.created")}
          value={when(created.created_at)}
        />
      )}
      {file.size !== null && (
        <KeyValue
          label={t("file.details.size")}
          value={formatBytes(file.size)}
        />
      )}
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="center"
        height="auto"
        gap={2}
      >
        <Text font="main-ui-body" color="text-03">
          {t("file.details.origin")}
        </Text>
        {file.uploaded ? (
          <Text font="main-ui-body" color="text-04">
            {t("file.details.uploaded")}
          </Text>
        ) : file.chat_id ? (
          <Button
            size="sm"
            prominence="tertiary"
            rightIcon={SvgExternalLink}
            {...navigation.linkTo(
              routeWithQuery("/app", {
                [SEARCH_PARAM_NAMES.CHAT_ID]: file.chat_id,
              })
            )}
          >
            {t("file.details.openChat")}
          </Button>
        ) : (
          <Text font="main-ui-body" color="text-04">
            {t("file.details.unknownChat")}
          </Text>
        )}
      </Section>
      <Card padding={3} border="solid" color="transparent">
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="center"
          height="auto"
          gap={3}
        >
          <Content
            title={t("file.details.searchable")}
            description={t("file.details.searchableDescription")}
          />
          <InputSwitch
            aria-label={t("file.details.searchable")}
            disabled={readOnly}
            checked={searchable}
            onCheckedChange={async (on) => {
              setSearchable(on);
              try {
                await updateFile(file.id, { searchable: on });
                toast.success(
                  t("toasts.searchable", { on: String(on), name: file.name })
                );
              } catch (error) {
                setSearchable(!on);
                toast.error(
                  t("toasts.error", {
                    detail: error instanceof Error ? error.message : "",
                  })
                );
              } finally {
                await revalidateLibrary();
              }
            }}
          />
        </Section>
      </Card>
    </Section>
  );
}

interface FileVersionsProps {
  detail: LibraryFileDetail;
  // The version the viewer shows
  shown: number;
  // A trashed file: no version can be restored
  readOnly: boolean;
  // After a version opens or is restored, so the dialog can close
  onOpened: () => void;
}

export function FileVersions({
  detail,
  shown,
  readOnly,
  onOpened,
}: FileVersionsProps) {
  const { file, versions } = detail;
  const t = useTranslations("library");
  const ago = useLibraryTimeAgo();
  const navigation = useNavigation();
  const [comparing, setComparing] = useState<LibraryVersion | null>(null);
  const comparable = isComparableFile(
    file.name,
    file.mime_type ?? "application/octet-stream"
  );
  const latest = versions[0];

  async function restore(version: LibraryVersion) {
    try {
      await restoreVersion(file.id, version.version, file.version);
      toast.success(t("file.versions.restored", { number: version.version }));
      navigation.go(libraryFileHref(file.id), { replace: true });
      onOpened();
    } catch (error) {
      toast.error(
        t("toasts.error", {
          detail: error instanceof Error ? error.message : "",
        })
      );
    } finally {
      await revalidateLibrary();
    }
  }

  return (
    <Section gap={1} alignItems="stretch" height="auto" padding={1}>
      {comparing && latest && (
        <CompareModal
          name={file.name}
          from={comparing}
          to={latest}
          onClose={() => setComparing(null)}
        />
      )}
      {versions.map((version) => {
        const isLatest = version.version === file.version;
        const isShown = version.version === shown;
        return (
          <Card
            key={version.version}
            padding={2}
            border={isShown ? "solid" : "none"}
            color="transparent"
          >
            <Section
              flexDirection="row"
              justifyContent="between"
              alignItems="start"
              height="auto"
              gap={2}
            >
              <Content
                title={t("file.versions.number", { number: version.version })}
                description={[version.version_reason, ago(version.created_at)]
                  .filter(Boolean)
                  .join(" · ")}
                descriptionMaxLines={2}
                badge={
                  isLatest
                    ? { title: t("file.versions.latest") }
                    : isShown
                      ? { title: t("file.versions.viewing"), color: "info" }
                      : undefined
                }
              />
              <Section
                flexDirection="row"
                width="auto"
                justifyContent="end"
                alignItems="center"
                height="auto"
                gap={0.5}
              >
                {!isShown && (
                  <Button
                    size="sm"
                    prominence="tertiary"
                    icon={SvgExternalLink}
                    aria-label={t("file.versions.open", {
                      number: version.version,
                    })}
                    tooltip={t("file.versions.open", {
                      number: version.version,
                    })}
                    onClick={() => {
                      navigation.go(libraryFileHref(file.id, version.version), {
                        replace: true,
                        scroll: false,
                      });
                      onOpened();
                    }}
                  />
                )}
                {!isLatest && !readOnly && (
                  <Button
                    size="sm"
                    prominence="tertiary"
                    icon={SvgRevert}
                    aria-label={t("file.versions.restore", {
                      number: version.version,
                    })}
                    tooltip={t("file.versions.restore", {
                      number: version.version,
                    })}
                    onClick={() => restore(version)}
                  />
                )}
                {!isLatest && comparable && (
                  <Button
                    size="sm"
                    prominence="tertiary"
                    icon={SvgColumn}
                    aria-label={t("file.versions.compare", {
                      number: version.version,
                    })}
                    tooltip={t("file.versions.compare", {
                      number: version.version,
                    })}
                    onClick={() => setComparing(version)}
                  />
                )}
              </Section>
            </Section>
          </Card>
        );
      })}
      {!comparable && versions.length > 1 && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("file.versions.compareUnavailable")}
        </Text>
      )}
    </Section>
  );
}

interface CompareModalProps {
  name: string;
  from: LibraryVersion;
  to: LibraryVersion;
  onClose: () => void;
}

/** The changes from an older version to the latest, as a diff. */
function CompareModal({ name, from, to, onClose }: CompareModalProps) {
  const t = useTranslations("library.file.versions");
  const { data, error } = useSWR(
    ["library-compare", from.file_id, to.file_id],
    async () => {
      const [oldText, newText] = await Promise.all([
        loadVersionText(from.file_id, name),
        loadVersionText(to.file_id, name),
      ]);
      if (oldText === null || newText === null)
        throw new Error(t("compareFailed"));
      return { oldText, newText };
    },
    { revalidateOnFocus: false }
  );
  const title = t("compareTitle", { from: from.version, to: to.version });
  return (
    <Modal open onOpenChange={(open) => !open && onClose()}>
      <Modal.Content width="xl" height="lg">
        <Modal.Header icon={SvgColumn} title={title} onClose={onClose} />
        <Modal.Body padding={2} alignItems="stretch">
          {error ? (
            <IllustrationContent
              illustration={SvgNoResult}
              title={t("compareFailed")}
            />
          ) : !data ? (
            <LineLoader lines={6} />
          ) : data.oldText === data.newText ? (
            <IllustrationContent
              illustration={SvgEmpty}
              title={t("noChanges")}
            />
          ) : (
            <DiffBody
              title={name}
              oldText={data.oldText}
              newText={data.newText}
            />
          )}
        </Modal.Body>
      </Modal.Content>
    </Modal>
  );
}
