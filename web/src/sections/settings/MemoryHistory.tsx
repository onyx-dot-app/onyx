"use client";

import { useState } from "react";
import useSWR from "swr";
import { useFormatter, useTranslations } from "next-intl";
import { Button, Card, Text } from "@opal/components";
import { SvgRevert } from "@opal/icons";
import { Section, toast } from "@opal/layouts";
import { CardLoader } from "@opal/loaders";
import { DiffBody } from "@/lib/timeline/components/bodies/DiffBody";
import { errorHandlingFetcher, errorHandlingFetchWith } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import type { MemoryRevision } from "@/lib/types";

/** Each change to the user's memory, from a chat, a dream or an undo, with
 * what it changed and an undo. */
export default function MemoryHistory() {
  const t = useTranslations("settings.memory.history");
  const format = useFormatter();
  const { appName } = useSettings();
  const { refreshUser } = useUser();
  const [undoing, setUndoing] = useState<number | null>(null);
  const { data, error, mutate } = useSWR<MemoryRevision[], Error>(
    SWR_KEYS.memoryHistory,
    errorHandlingFetcher
  );

  async function undo(revisionId: number) {
    setUndoing(revisionId);
    try {
      await errorHandlingFetchWith<null>(
        `/api/user/memory/history/${revisionId}/undo`,
        { method: "POST" }
      );
      toast.success(t("toasts.undone"));
      await Promise.all([mutate(), refreshUser()]);
    } catch (undoError: unknown) {
      toast.error(
        undoError instanceof Error && undoError.message
          ? undoError.message
          : t("toasts.undoFailed")
      );
    } finally {
      setUndoing(null);
    }
  }

  if (error) {
    return (
      <Text as="p" font="secondary-body" color="text-03">
        {t("loadFailed")}
      </Text>
    );
  }
  if (!data)
    return <CardLoader rounding={3} padding={2} descriptionLines={2} />;
  if (data.length === 0) {
    return (
      <Text as="p" font="secondary-body" color="text-03">
        {t("empty", { appName })}
      </Text>
    );
  }

  return (
    <Section gap={1} alignItems="stretch" height="auto">
      <Text as="p" font="secondary-body" color="text-03">
        {t("description", { appName })}
      </Text>
      {data.map((revision) => (
        <Card key={revision.id} border="solid" rounding={3} padding={2}>
          <Section gap={0.5} alignItems="stretch" height="auto">
            <Section
              flexDirection="row"
              justifyContent="between"
              alignItems="center"
              height="auto"
            >
              <Text as="p" font="main-ui-action">
                {t("heading", {
                  source: revision.source,
                  date: format.dateTime(new Date(revision.created_at), {
                    dateStyle: "medium",
                    timeStyle: "short",
                  }),
                })}
              </Text>
              {revision.undone_at ? (
                <Text as="p" font="secondary-body" color="text-03">
                  {t("undone")}
                </Text>
              ) : (
                <Button
                  prominence="tertiary"
                  size="sm"
                  icon={SvgRevert}
                  disabled={undoing !== null}
                  onClick={() => void undo(revision.id)}
                >
                  {t("undoButton.label")}
                </Button>
              )}
            </Section>
            {revision.changes.map((change) => (
              <DiffBody
                key={change.path}
                title={change.path}
                oldText={change.removed.join("\n")}
                newText={change.added.join("\n")}
              />
            ))}
          </Section>
        </Card>
      ))}
    </Section>
  );
}
