"use client";

import { useTranslations } from "next-intl";
import type { TaskPage } from "@onyx-ai/shared/api";
import { InputSingleSelect, type SelectOption } from "@opal/components";
import { InputVertical } from "@opal/layouts";
import { useEditableHostedPages } from "@/lib/hostedPages/hooks";
import { useSettings } from "@/lib/settings/hooks";
import DetailSection from "@/sections/customize/DetailSection";
import ActionPoliciesLoadError from "@/sections/scheduledTasks/ActionPoliciesLoadError";

// The option that names no page. A page's value is its artifact ID, a UUID.
const NO_PAGE = "none";

interface TaskPagePickerProps {
  /** The artifact ID of the chosen page; null for no page. */
  value: string | null;
  onChange: (pageId: string | null) => void;
  /** The page that the saved task names, which can be gone. */
  saved: TaskPage | null;
}

/** The hosted page that an automation refreshes: a page that the user can
 * edit, or none. It shows while hosted pages are on, and for a task that
 * names a page, so that its owner can take the page off. */
export default function TaskPagePicker({
  value,
  onChange,
  saved,
}: TaskPagePickerProps) {
  const t = useTranslations("scheduledTasks.editor.fields.page");
  const enabled = useSettings().hosted_pages_enabled ?? false;
  const { data, error, mutate } = useEditableHostedPages(enabled);
  if (!enabled && saved === null) return null;

  const pages: SelectOption[] = (data ?? []).map((page) => ({
    value: page.artifact_id,
    title: page.title ?? page.name,
    // A page of another user names its owner, so two pages of one name
    // read apart.
    suffix:
      page.role === "OWNER"
        ? page.title
          ? page.name
          : undefined
        : t("sharedBy", { owner: page.owner_email }),
  }));
  // The list has no page while hosted pages are off, so the saved page keeps
  // its row.
  if (!enabled && saved?.name)
    pages.push({ value: saved.artifact_id, title: saved.name });
  const gone =
    saved !== null && !saved.available && value === saved.artifact_id;

  return (
    <DetailSection title={t("label")}>
      <InputVertical
        title={t("label")}
        suffix="optional"
        description={t("description")}
        error={gone ? t("gone") : undefined}
        warning={enabled ? undefined : t("off")}
        subDescription={
          enabled && data?.length === 0 && !gone ? t("empty") : undefined
        }
      >
        {enabled && !data && error ? (
          <ActionPoliciesLoadError
            retry={() => void mutate()}
            message={t("loadFailed")}
          />
        ) : (
          <InputSingleSelect
            aria-label={t("label")}
            value={value ?? NO_PAGE}
            onValueChange={(next) => onChange(next === NO_PAGE ? null : next)}
            defaultOption={NO_PAGE}
            placeholder={t("placeholder")}
            loading={enabled && !data}
            isError={gone}
            options={[{ value: NO_PAGE, title: t("none") }, ...pages]}
            data-testid="scheduled-task-page"
          />
        )}
      </InputVertical>
    </DetailSection>
  );
}
