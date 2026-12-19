"use client";

import { useRef, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  Collapsible,
  InputCurrency,
  InputNumber,
  InputSingleSelect,
  Modal,
  Tag,
  Text,
  type SelectOption,
} from "@opal/components";
import {
  Content,
  InputErrorText,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { markdown } from "@opal/utils";
import type { IconFunctionComponent } from "@opal/types";
import { SvgTrash } from "@opal/icons";
import {
  createSpendingLimit,
  deleteSpendingLimit,
  resetSpendingLimitUsage,
  updateSpendingLimit,
} from "@/lib/spendingLimits/svc";
import {
  LIMIT_ACTIONS,
  LimitAction,
  PERIODS,
  type CardPath,
  type GroupSpendingLimitCards,
  type SpendingLimit,
  type SpendingLimitCard,
  spendingLimitModelIds,
} from "@/lib/spendingLimits/types";
import {
  MAX_TOKEN_BUDGET_THOUSANDS,
  draftError,
  draftRequest,
  sharesBucket,
  newDraft,
  toDraft,
  unpricedModels,
  type DraftLimit,
} from "@/views/admin/SpendingLimitsPage/draft";
import {
  GroupCardKind,
  KIND_ICON,
  groupCardPath,
} from "@/views/admin/SpendingLimitsPage/GroupLimitCards";
import {
  formatUsdCents,
  limitModels,
} from "@/views/admin/SpendingLimitsPage/summary";
import { SimpleModelSelector } from "@/lib/languageModels/components";
import { useLanguageModels } from "@/lib/languageModels/hooks";
import { filterModelConfigurations } from "@/lib/languageModels/options";
import { useSettings } from "@/lib/settings/hooks";

const EMPTY_CARD: SpendingLimitCard = { enabled: true, limits: [] };

/** What the modal works on: a known card, where `limitId` names a saved limit
 *  to change and its absence adds one; or a group card the modal asks for. */
export type LimitModalTarget =
  | {
      kind: "card";
      path: CardPath;
      card: SpendingLimitCard;
      description: string;
      icon: IconFunctionComponent;
      limitId?: number;
      /** Pool cards track usage; per-user and per-member cards do not. */
      showUsage?: boolean;
    }
  | {
      kind: "group";
      groups: { id: number; name: string; memberCount: number }[];
      cardsOf: (groupId: number) => GroupSpendingLimitCards | undefined;
      /** Set on a group's own page, which skips the group picker. */
      groupId?: number;
      kinds: GroupCardKind[];
    };

interface LimitModalProps {
  target: LimitModalTarget;
  modelOptions: SelectOption[];
  /** Models Onyx has no price for, so a cost limit on them is refused. */
  unpricedModelIds: readonly number[];
  onClose: () => void;
  onSaved: () => void;
}

/** Creates one limit, or changes or deletes one saved limit. Mount it only
 *  while open, so each opening starts from the saved values. */
export default function LimitModal({
  target,
  modelOptions,
  unpricedModelIds,
  onClose,
  onSaved,
}: LimitModalProps) {
  const t = useTranslations("admin.spendingLimits");
  const format = useFormatter();
  const { llmProviders, modelPaging } = useLanguageModels();
  const { hide_provider_grouping } = useSettings();
  const isGroup = target.kind === "group";
  const limitId = isGroup ? undefined : target.limitId;
  const [groupId, setGroupId] = useState(isGroup ? target.groupId : undefined);
  const [groupKind, setGroupKind] = useState(
    isGroup ? target.kinds[0]! : GroupCardKind.POOL
  );
  const [row, setRow] = useState(() => {
    const initialCards =
      isGroup && target.groupId !== undefined
        ? target.cardsOf(target.groupId)
        : undefined;
    const limits = isGroup
      ? ((target.kinds[0] === GroupCardKind.POOL
          ? initialCards?.pool.limits
          : initialCards?.per_member.limits) ?? [])
      : target.card.limits;
    const saved = limits.find((limit) => limit.id === limitId);
    return saved ? toDraft(saved) : newDraft(limits);
  });
  const [edited, setEdited] = useState(limitId !== undefined);
  // Until the admin picks a period, a new group limit takes the first period
  // free on the card that the group and type pickers point to.
  const [periodPicked, setPeriodPicked] = useState(false);
  const [busy, setBusy] = useState(false);
  // State updates land after the click, so a fast second click needs a ref.
  const inFlight = useRef(false);

  let path: CardPath | null = null;
  let card = EMPTY_CARD;
  if (!isGroup) {
    path = target.path;
    card = target.card;
  } else if (groupId !== undefined) {
    path = groupCardPath(groupId, groupKind);
    const cards = target.cardsOf(groupId);
    card =
      (groupKind === GroupCardKind.POOL ? cards?.pool : cards?.per_member) ??
      EMPTY_CARD;
  }
  const saved = row.saved;
  // A member of several groups continues while another group's pool has room.
  const groupPool = path !== null && /^groups\/\d+\/pool$/.test(path);
  // The card refetches while the modal is open; show its usage, not the
  // usage from when the modal opened.
  const current = saved && card.limits.find((limit) => limit.id === saved.id);
  const others = card.limits.filter((limit) => limit.id !== saved?.id);
  const error = draftError(row, others, unpricedModelIds);
  const shownError = edited ? error : undefined;
  const ids = row.modelConfigurationIds;
  // An input settles its value in its own Enter handler, before the Enter
  // that saves reaches this modal; the ref holds that settled draft. Every
  // change goes through `change`, so the ref never lags the state.
  const rowRef = useRef(row);
  const change = (fields: Partial<DraftLimit>) => {
    rowRef.current = { ...rowRef.current, ...fields };
    setRow(rowRef.current);
  };
  const update = (fields: Partial<DraftLimit>) => {
    setEdited(true);
    change(fields);
  };
  const pickable = filterModelConfigurations(llmProviders ?? []).map((p) => ({
    ...p,
    model_configurations: p.model_configurations.filter(
      (m) => m.id === undefined || !ids.includes(m.id)
    ),
  }));

  const retarget = (
    nextGroupId: number | undefined,
    nextKind: GroupCardKind
  ) => {
    if (!isGroup || saved || periodPicked || nextGroupId === undefined) return;
    const cards = target.cardsOf(nextGroupId);
    const limits =
      (nextKind === GroupCardKind.POOL
        ? cards?.pool.limits
        : cards?.per_member.limits) ?? [];
    change({ period: newDraft(limits).period });
  };

  // A request in flight closes the modal when it ends, so the modal stays
  // open until then: an earlier request must never close a later editor.
  const dismiss = () => {
    if (!inFlight.current) onClose();
  };

  async function run(
    action: (cardPath: CardPath) => Promise<SpendingLimitCard>,
    done: string,
    failed: "card.saveFailed" | "row.resetUsage.failed"
  ) {
    if (path === null || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    try {
      await action(path);
      toast.success(done);
      onSaved();
      onClose();
    } catch (e) {
      toast.error(
        t(failed, { error: e instanceof Error ? e.message : String(e) })
      );
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  const save = () =>
    run(
      (p) =>
        saved
          ? updateSpendingLimit(saved.id, {
              ...draftRequest(rowRef.current),
              expected_period: saved.period,
              expected_model_configuration_ids: [
                ...spendingLimitModelIds(saved),
              ],
            })
          : createSpendingLimit(p, draftRequest(rowRef.current)),
      t("card.saved"),
      "card.saveFailed"
    );
  const remove = (id: number) =>
    run(() => deleteSpendingLimit(id), t("modal.deleted"), "card.saveFailed");
  const resetUsage = (limit: SpendingLimit) =>
    run(
      () => resetSpendingLimitUsage(limit),
      t("row.resetUsage.done"),
      "row.resetUsage.failed"
    );

  const usageLines =
    !isGroup && current && sharesBucket(row, current)
      ? [
          target.showUsage &&
            current.cost_budget_cents !== null && [
              t("modal.spent"),
              formatUsdCents(format, current.used_cost_cents ?? 0, {
                stripWholeZeroCents: false,
              }),
            ],
          target.showUsage &&
            current.token_budget !== null && [
              t("modal.tokensUsed"),
              format.number(current.used_tokens ?? 0, { notation: "compact" }),
            ],
          [
            t("row.nextReset"),
            `${format.dateTime(new Date(current.reset_at), {
              dateStyle: "medium",
              timeStyle: "short",
              timeZone: "UTC",
            })} UTC`,
          ],
        ].filter((line): line is string[] => line !== false)
      : null;

  return (
    <Modal open onOpenChange={(open) => !open && dismiss()}>
      <Modal.Content width="md">
        <Modal.Header
          icon={isGroup ? KIND_ICON[groupKind] : target.icon}
          title={
            limitId !== undefined ? t("modal.editTitle") : t("card.addLimit")
          }
          description={
            isGroup
              ? t(`groups.new.${groupKind}.description`)
              : target.description
          }
          onClose={dismiss}
        />
        <Modal.Body gap={3} alignItems="stretch">
          {isGroup && (
            <Section
              flexDirection="row"
              wrap
              alignItems="start"
              gap={1}
              height="auto"
            >
              {target.groupId === undefined && (
                <Section
                  width="auto"
                  height="auto"
                  alignItems="stretch"
                  className="min-w-44 flex-1"
                >
                  <InputSingleSelect
                    value={groupId === undefined ? "" : String(groupId)}
                    onValueChange={(v) => {
                      const next = v === "" ? undefined : Number(v);
                      setGroupId(next);
                      retarget(next, groupKind);
                    }}
                    placeholder={t("groups.picker.placeholder")}
                    options={target.groups.map((group) => ({
                      value: String(group.id),
                      title: group.name,
                      description: t("groups.members", {
                        count: group.memberCount,
                      }),
                    }))}
                    search
                  />
                </Section>
              )}
              <Section
                width="auto"
                height="auto"
                alignItems="stretch"
                className="min-w-44 flex-1"
              >
                <InputSingleSelect
                  value={groupKind}
                  onValueChange={(v) => {
                    const picked = target.kinds.find((kind) => kind === v);
                    if (picked) {
                      setGroupKind(picked);
                      retarget(groupId, picked);
                    }
                  }}
                  defaultOption={target.kinds[0]}
                  placeholder={t("groups.kind.placeholder")}
                  options={target.kinds.map((kind) => ({
                    value: kind,
                    title: t(`groups.${kind}.title`),
                    description: t(`groups.${kind}.description`),
                    icon: KIND_ICON[kind],
                  }))}
                />
              </Section>
            </Section>
          )}
          <InputVertical
            title={t("row.model.title")}
            subDescription={t("row.model.description")}
          >
            <Section alignItems="stretch" gap={1} height="auto">
              <SimpleModelSelector
                providers={pickable}
                value={null}
                showProviderName
                grouped={!hide_provider_grouping}
                modelPaging={modelPaging}
                placeholder={t(
                  ids.length === 0
                    ? "row.model.allModels"
                    : "row.model.placeholderMore"
                )}
                aria-label={t("row.model.placeholder")}
                disabled={busy}
                onChange={(id) =>
                  update({ modelConfigurationIds: [...ids, id] })
                }
              />
              {ids.length > 0 && (
                <Section
                  flexDirection="row"
                  justifyContent="start"
                  gap={0.5}
                  height="auto"
                  wrap
                >
                  {limitModels(ids, row.saved, modelOptions).map((model) => (
                    <Tag
                      key={model.value}
                      title={model.title}
                      icon={model.icon}
                      disabled={busy}
                      onRemove={() =>
                        update({
                          modelConfigurationIds: ids.filter(
                            (id) => String(id) !== model.value
                          ),
                        })
                      }
                    />
                  ))}
                </Section>
              )}
            </Section>
          </InputVertical>
          <InputVertical
            title={t("row.period.title")}
            subDescription={t(`row.period.options.${row.period}.helper`)}
          >
            <InputSingleSelect
              value={row.period}
              onValueChange={(v) => {
                const period = PERIODS.find((p) => p === v);
                if (period) {
                  setPeriodPicked(true);
                  update({ period });
                }
              }}
              defaultOption={row.period}
              placeholder={t("row.period.placeholder")}
              options={PERIODS.map((period) => ({
                value: period,
                title: t(`row.period.options.${period}.title`),
                description: t(`row.period.options.${period}.description`),
              }))}
              disabled={busy}
            />
          </InputVertical>
          <InputVertical title={t("row.whenReached.title")}>
            <InputSingleSelect
              value={row.action}
              onValueChange={(v) => {
                const action = LIMIT_ACTIONS.find((a) => a === v);
                if (action) update({ action });
              }}
              defaultOption={row.action}
              placeholder={t("row.whenReached.placeholder")}
              options={LIMIT_ACTIONS.map((action) => ({
                value: action,
                title: t(`row.whenReached.options.${action}.title`),
                description: t(
                  groupPool && action === LimitAction.BLOCK
                    ? "row.whenReached.groupPool.description"
                    : `row.whenReached.options.${action}.description`
                ),
              }))}
              disabled={busy}
            />
          </InputVertical>
          {shownError === "duplicate" && (
            <InputErrorText>{t("row.errors.duplicate")}</InputErrorText>
          )}
          <Section
            gap={1}
            alignItems="stretch"
            height="auto"
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.nativeEvent.isComposing &&
                e.target instanceof HTMLInputElement &&
                e.target.value.trim() !== "" &&
                document.activeElement === e.target &&
                path !== null &&
                draftError(rowRef.current, others, unpricedModelIds) ===
                  undefined &&
                !busy
              ) {
                e.preventDefault();
                void save();
              }
            }}
          >
            <Section
              flexDirection="row"
              wrap
              alignItems="start"
              gap={1}
              height="auto"
            >
              {/* A limit uses one budget kind; a saved limit with both stays editable. */}
              <Section
                width="auto"
                height="auto"
                alignItems="stretch"
                className="min-w-60 flex-1"
              >
                <InputVertical title={t("row.cost.title")}>
                  <InputCurrency
                    value={row.costDollars}
                    onChange={(costDollars) => update({ costDollars })}
                    precision={
                      row.costDollars !== null &&
                      Math.abs(
                        row.costDollars * 100 -
                          Math.round(row.costDollars * 100)
                      ) > 1e-9
                        ? 6
                        : undefined
                    }
                    placeholder={t("row.cost.placeholder")}
                    suffix={t("row.cost.suffix")}
                    disabled={busy}
                  />
                </InputVertical>
              </Section>
              <Section
                width="auto"
                height="auto"
                alignItems="stretch"
                className="min-w-60 flex-1"
              >
                <InputVertical title={t("row.tokens.title")}>
                  <InputNumber
                    value={row.tokenThousands}
                    onChange={(tokenThousands) => update({ tokenThousands })}
                    min={1}
                    max={MAX_TOKEN_BUDGET_THOUSANDS}
                    plain
                    valueSuffix={t("row.tokens.suffix")}
                    suffix={
                      row.tokenThousands === null
                        ? undefined
                        : t("row.tokens.unit")
                    }
                    placeholder={t("row.tokens.placeholder")}
                    disabled={busy}
                  />
                </InputVertical>
              </Section>
            </Section>
            {shownError === "unpriced" ? (
              <InputErrorText>
                {markdown(
                  t("row.errors.unpriced", {
                    models: format.list(
                      limitModels(
                        unpricedModels(row, unpricedModelIds),
                        saved,
                        modelOptions
                      ).map((model) => model.title)
                    ),
                  })
                )}
              </InputErrorText>
            ) : shownError && shownError !== "duplicate" ? (
              <InputErrorText>{t(`row.errors.${shownError}`)}</InputErrorText>
            ) : (
              <Text font="secondary-body" color="text-03">
                {t(
                  row.action === LimitAction.ALERT_ONLY
                    ? "row.whenReached.alert.description"
                    : groupPool
                      ? "row.whenReached.groupPool.description"
                      : ids.length > 0
                        ? "row.whenReached.blockModel.description"
                        : "row.whenReached.blockAll.description"
                )}
              </Text>
            )}
          </Section>
          {usageLines && (
            <Collapsible.Root defaultOpen={false}>
              <Collapsible.Header name={t("modal.usage")}>
                <Content
                  font="main-ui-action"
                  title={t("modal.usage")}
                  titleColor="text-03"
                />
              </Collapsible.Header>
              <Collapsible.Content paddingTop={2}>
                <Section gap={1} alignItems="stretch" height="auto">
                  {usageLines.map(([label, value]) => (
                    <Section
                      key={label}
                      flexDirection="row"
                      justifyContent="between"
                      gap={1}
                      height="auto"
                    >
                      <Text font="secondary-body" color="text-03">
                        {label}
                      </Text>
                      <Text font="secondary-action" color="text-04">
                        {value}
                      </Text>
                    </Section>
                  ))}
                  <Section gap={0} alignItems="start" height="auto">
                    <Button
                      prominence="secondary"
                      size="md"
                      disabled={busy}
                      onClick={() => current && void resetUsage(current)}
                    >
                      {t("row.resetUsage.label")}
                    </Button>
                  </Section>
                </Section>
              </Collapsible.Content>
            </Collapsible.Root>
          )}
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            left={
              saved && (
                <Button
                  icon={SvgTrash}
                  prominence="tertiary"
                  variant="danger"
                  disabled={busy}
                  onClick={() => void remove(saved.id)}
                >
                  {t("modal.delete")}
                </Button>
              )
            }
            cancel={
              <Button prominence="secondary" disabled={busy} onClick={dismiss}>
                {t("card.cancel")}
              </Button>
            }
            submit={
              <Button
                disabled={path === null || error !== undefined || busy}
                onClick={() => void save()}
              >
                {limitId !== undefined ? t("modal.save") : t("card.create")}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
