"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  Divider,
  Dropdown,
  LineItemButton,
  ProgressRing,
  Text,
  type SelectOption,
} from "@opal/components";
import { useScreenSize } from "@opal/hooks";
import { ContentAction, Section, toast } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import {
  SvgAlertCircle,
  SvgBell,
  SvgChevronRight,
  SvgMoreHorizontal,
  SvgPlug,
  SvgPlusCircle,
  SvgUnplug,
} from "@opal/icons";
import { richNodes } from "@opal/utils";
import { setSpendingLimitCardEnabled } from "@/lib/spendingLimits/svc";
import {
  LimitAction,
  PERIODS,
  spendingLimitModelIds,
  type CardPath,
  type SpendingLimit,
  type SpendingLimitCard,
} from "@/lib/spendingLimits/types";
import LimitModal from "@/views/admin/SpendingLimitsPage/LimitModal";
import {
  useLimitSummary,
  useModelsLabel,
} from "@/views/admin/SpendingLimitsPage/summary";

const FULL_PERCENT = 100;

/** The largest share of the limit's budgets used this period, as a percent. */
function usagePercent(limit: SpendingLimit): number | null {
  const shares = [
    limit.cost_budget_cents && limit.used_cost_cents != null
      ? limit.used_cost_cents / limit.cost_budget_cents
      : null,
    limit.token_budget && limit.used_tokens != null
      ? limit.used_tokens / (limit.token_budget * 1000)
      : null,
  ].filter((share): share is number => share !== null);
  return shares.length === 0 ? null : Math.max(...shares) * FULL_PERCENT;
}

/** All-models limits first, then model limits, each from day to month;
 *  alerts last. */
function rowOrder(a: SpendingLimit, b: SpendingLimit): number {
  const rank = (l: SpendingLimit) =>
    Number(l.action !== LimitAction.BLOCK) * 2 +
    Number(spendingLimitModelIds(l).length > 0);
  return (
    rank(a) - rank(b) ||
    PERIODS.findIndex((p) => p === a.period) -
      PERIODS.findIndex((p) => p === b.period)
  );
}

/** One stored card shown in a LimitCard, e.g. a group's shared budget. */
export interface LimitCardPart {
  path: CardPath;
  card: SpendingLimitCard;
  /** Leads each row's description when a card shows several parts. */
  label?: string;
  /** The edit modal's description, naming the card. */
  modalDescription: string;
  /** Pool cards track usage; per-user and per-member cards do not. */
  showUsage: boolean;
  /** Read-only when false: the caller can see the part but not change it. */
  canEdit: boolean;
  /** Shown in a read-only part to say why it can't be edited. */
  readOnlyNote?: string | RichStr;
}

interface LimitCardProps {
  title: string | RichStr;
  description: string | RichStr;
  icon: IconFunctionComponent;
  parts: LimitCardPart[];
  modelOptions: SelectOption[];
  /** Models Onyx has no price for; see LimitModal. */
  unpricedModelIds: readonly number[];
  onSaved: () => void;
  /** Shows an Add Limit button in the header. */
  onAdd?: () => void;
  "data-testid"?: string;
}

/** Limits as a list, one row each. A row opens its limit in the edit modal. */
export default function LimitCard({
  title,
  description,
  icon,
  parts,
  modelOptions,
  unpricedModelIds,
  onSaved,
  onAdd,
  "data-testid": testId,
}: LimitCardProps) {
  const t = useTranslations("admin.spendingLimits");
  const { isMobile } = useScreenSize();
  const summarize = useLimitSummary();
  const modelsLabel = useModelsLabel(modelOptions);
  // The path, not the part: the modal must see the card as last fetched.
  const [editing, setEditing] = useState<[CardPath, number] | null>(null);
  const editingPart = editing && parts.find((p) => p.path === editing[0]);
  const [saving, setSaving] = useState(false);
  const filled = parts.filter((part) => part.card.limits.length > 0);
  const toggles = filled.filter((part) => part.canEdit);
  const allOff = filled.length > 0 && filled.every((p) => !p.card.enabled);

  /** Returns whether the switch saved. */
  async function setEnabled(
    part: LimitCardPart,
    enabled: boolean
  ): Promise<boolean> {
    setSaving(true);
    try {
      await setSpendingLimitCardEnabled(part.path, enabled);
      toast.success(t("card.saved"));
      onSaved();
      return true;
    } catch (error) {
      toast.error(
        t("card.saveFailed", {
          error: error instanceof Error ? error.message : String(error),
        })
      );
      return false;
    } finally {
      setSaving(false);
    }
  }

  // Stops at the first refusal, so a refused part never leaves the next part
  // turned on behind a success message.
  async function enableAll() {
    for (const part of toggles) {
      if (!(await setEnabled(part, true))) return;
    }
  }

  function rows(part: LimitCardPart) {
    const off = !part.card.enabled;
    // ICU select arguments: "none" leaves the part out of the message.
    const partName = part.label || "none";
    return [...part.card.limits].sort(rowOrder).map((limit) => {
      const label = modelsLabel(limit);
      const alert = limit.action !== LimitAction.BLOCK;
      // A percentage alert is set through the API; the modal edits budgets.
      const percentAlert = limit.threshold_percent !== null;
      const editable = part.canEdit && !percentAlert;
      const percent =
        part.showUsage && !off && !alert ? usagePercent(limit) : null;
      const over = percent !== null && percent >= FULL_PERCENT;
      return (
        <LineItemButton
          key={limit.id}
          rounding={3}
          titleMaxLines={1}
          title={label.title}
          badge={
            alert ? { title: t("alerts.badge"), icon: SvgBell } : undefined
          }
          tooltip={percentAlert ? t("alerts.description") : label.full}
          description={richNodes(
            t.rich("card.rowDescription", {
              part: partName,
              off: String(off && !allOff),
              summary: () =>
                limit.threshold_percent === null
                  ? summarize(limit)
                  : t("alerts.rowDescription", {
                      target: t("alerts.percent", {
                        percent: limit.threshold_percent,
                      }),
                      period: t(`card.summary.period.${limit.period}`),
                    }),
            })
          )}
          disabled={!editable}
          onClick={
            editable ? () => setEditing([part.path, limit.id]) : undefined
          }
          aria-label={
            editable
              ? t("card.editLimit", {
                  models: label.title,
                  part: partName,
                  period: t(`row.period.options.${limit.period}.title`),
                })
              : undefined
          }
          rightChildren={
            <Section
              flexDirection="row"
              gap={1}
              width="fit"
              height="auto"
              className="self-start"
            >
              {percent !== null && (
                <>
                  {isMobile ? (
                    <span className="sr-only">
                      {t("card.summary.used", { percent: Math.round(percent) })}
                    </span>
                  ) : (
                    <Text
                      font="main-ui-muted"
                      color={over ? "status-error-05" : "text-03"}
                    >
                      {t("card.summary.used", { percent: Math.round(percent) })}
                    </Text>
                  )}
                  <Section
                    gap={0}
                    width={1.25}
                    height={1.25}
                    padding={over ? 0.5 : 0.25}
                    className={over ? "text-status-error-05" : undefined}
                  >
                    {over ? (
                      <SvgAlertCircle size={16} aria-hidden />
                    ) : (
                      <ProgressRing value={percent} aria-hidden />
                    )}
                  </Section>
                </>
              )}
              {editable && (
                <Section
                  gap={0}
                  width={1.5}
                  height={1.5}
                  alignItems="center"
                  justifyContent="center"
                >
                  <SvgChevronRight
                    size={16}
                    className="stroke-text-02"
                    aria-hidden
                  />
                </Section>
              )}
            </Section>
          }
        />
      );
    });
  }

  const reenable = allOff && toggles.length > 0 && (
    <Button
      prominence="secondary"
      disabled={saving}
      onClick={() => void enableAll()}
    >
      {t("card.reenable")}
    </Button>
  );
  // A single fully-off part needs only Re-enable; parts can be turned on
  // one at a time from the menu.
  const toggleMenu =
    toggles.length === 0 || (allOff && toggles.length === 1) ? null : (
      <Dropdown>
        <Dropdown.Trigger asChild>
          <Button
            icon={SvgMoreHorizontal}
            prominence="tertiary"
            tooltip={t("card.menu")}
            aria-label={t("card.menu")}
            disabled={saving}
          />
        </Dropdown.Trigger>
        <Dropdown.Data
          label={t("card.menu")}
          items={toggles.map((part) => {
            const on = part.card.enabled;
            const name = part.label ?? t("card.allLimits");
            return {
              kind: "action" as const,
              id: part.path,
              icon: on ? SvgUnplug : SvgPlug,
              title: t(on ? "card.turnOff.title" : "card.turnOn.title", {
                name,
              }),
              description: on ? t("card.turnOff.description") : undefined,
              onSelect: () => void setEnabled(part, !on),
            };
          })}
        />
      </Dropdown>
    );

  return (
    <Card
      padding={0}
      rounding={4}
      border="solid"
      color={allOff ? "background-tint-02" : "background-tint-00"}
      className="overflow-hidden"
      data-testid={testId ?? `spending-limit-card-${parts[0]?.path}`}
    >
      <Section gap={0} alignItems="stretch" height="auto" padding={2}>
        <ContentAction
          font="main-ui-action"
          icon={icon}
          title={title}
          description={allOff ? t("card.inactive") : description}
          rightChildren={
            <Section
              flexDirection="row"
              gap={1}
              width="fit"
              height="auto"
              className="self-start"
            >
              {onAdd && parts.some((part) => part.canEdit) && (
                <Button
                  icon={SvgPlusCircle}
                  prominence="secondary"
                  onClick={onAdd}
                >
                  {t("card.addLimit")}
                </Button>
              )}
              {reenable}
              {toggleMenu}
            </Section>
          }
        />
      </Section>
      <Divider paddingParallel={0} paddingPerpendicular={0} />
      <Section
        gap={0}
        alignItems="stretch"
        height="auto"
        padding={[2, 2, 2, 8]}
        className={allOff ? undefined : "bg-background-tint-01"}
      >
        {filled
          .filter((part) => !part.canEdit && part.readOnlyNote)
          .map((part) => (
            <Section
              key={part.path}
              gap={0}
              alignItems="start"
              height="auto"
              padding={[0, 2, 2, 2]}
            >
              <Text font="secondary-body" color="text-03">
                {part.readOnlyNote}
              </Text>
            </Section>
          ))}
        {filled.flatMap(rows)}
      </Section>
      {editing && editingPart && (
        <LimitModal
          target={{
            kind: "card",
            path: editingPart.path,
            card: editingPart.card,
            limitId: editing[1],
            description: editingPart.modalDescription,
            icon,
            showUsage: editingPart.showUsage,
          }}
          modelOptions={modelOptions}
          unpricedModelIds={unpricedModelIds}
          onClose={() => setEditing(null)}
          onSaved={onSaved}
        />
      )}
    </Card>
  );
}
