"use client";

import { useRef, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  Divider,
  InputCurrency,
  InputNumber,
  InputSingleSelect,
  Modal,
  Tag,
  Text,
  useCreateModal,
  type SelectOption,
} from "@opal/components";
import {
  ConfirmationModalLayout,
  InputErrorText,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import type { IconFunctionComponent } from "@opal/types";
import { SvgTrash } from "@opal/icons";
import {
  resetSpendingLimitUsage,
  saveSpendingLimitCard,
} from "@/lib/spendingLimits/svc";
import {
  PERIODS,
  type CardPath,
  type GroupSpendingLimitCards,
  type SpendingLimitCard,
} from "@/lib/spendingLimits/types";
import {
  MAX_TOKEN_BUDGET_THOUSANDS,
  draftError,
  draftRequest,
  findSaved,
  keepsSavedBucket,
  newDraft,
  toDraft,
  toRequest,
  type DraftLimit,
} from "@/views/admin/SpendingLimitsPage/draft";
import {
  GroupCardKind,
  KIND_ICON,
  groupCardPath,
} from "@/views/admin/SpendingLimitsPage/GroupLimitCards";
import { limitModels } from "@/views/admin/SpendingLimitsPage/summary";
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
  onClose: () => void;
  onSaved: () => void;
}

/** Creates one limit, or changes or deletes one saved limit. Mount it only
 *  while open, so each opening starts from the saved values. */
export default function LimitModal({
  target,
  modelOptions,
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
    const limits = isGroup ? [] : target.card.limits;
    const saved = limits.find((limit) => limit.id === limitId);
    return saved ? toDraft(saved) : newDraft(limits);
  });
  const [edited, setEdited] = useState(limitId !== undefined);
  const [busy, setBusy] = useState(false);
  // State updates land after the click, so a fast second click needs a ref.
  const inFlight = useRef(false);
  const confirmDelete = useCreateModal();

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
  // The edited limit as the card holds it now, after any refetch.
  const current = row.saved ? findSaved(card.limits, row.saved) : undefined;
  const others = card.limits.filter((limit) => limit !== current);
  const error = draftError(row, others);
  const shownError = edited ? error : undefined;
  const ids = row.modelConfigurationIds;
  const update = (change: Partial<DraftLimit>) => {
    setEdited(true);
    setRow({ ...row, ...change });
  };
  const pickable = filterModelConfigurations(llmProviders ?? []).map((p) => ({
    ...p,
    model_configurations: p.model_configurations.filter(
      (m) => m.id === undefined || !ids.includes(m.id)
    ),
  }));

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
        saveSpendingLimitCard(p, card.enabled, [
          ...card.limits.map((l) =>
            l === current ? draftRequest(row) : toRequest(l)
          ),
          // A new limit, or one another admin deleted since the modal
          // opened, goes in as a new limit; the other rows stay as fetched.
          ...(current ? [] : [draftRequest(row)]),
        ]),
      t("card.saved"),
      "card.saveFailed"
    );
  const remove = () =>
    run(
      (p) => saveSpendingLimitCard(p, card.enabled, others.map(toRequest)),
      t("modal.deleted"),
      "card.saveFailed"
    );
  const resetUsage = () =>
    run(
      (p) => resetSpendingLimitUsage(p, (current ?? row.saved)!.id),
      t("row.resetUsage.done"),
      "row.resetUsage.failed"
    );

  const saved = row.saved;
  const usageLines =
    !isGroup && saved && keepsSavedBucket(row)
      ? [
          target.showUsage &&
            saved.cost_budget_cents !== null && [
              t("modal.spent"),
              format.number((saved.used_cost_cents ?? 0) / 100, {
                style: "currency",
                currency: "USD",
              }),
            ],
          target.showUsage &&
            saved.token_budget !== null && [
              t("modal.tokensUsed"),
              format.number(saved.used_tokens ?? 0, { notation: "compact" }),
            ],
          [
            t("row.nextReset"),
            `${format.dateTime(new Date(saved.reset_at), {
              dateStyle: "medium",
              timeStyle: "short",
              timeZone: "UTC",
            })} UTC`,
          ],
        ].filter((line): line is string[] => line !== false)
      : null;

  return (
    <>
      <Modal open onOpenChange={(open) => !open && onClose()}>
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
            onClose={onClose}
          />
          <Modal.Body twoTone={false} padding={2} gap={2} alignItems="stretch">
            {isGroup && (
              <Section
                flexDirection="row"
                alignItems="start"
                gap={1}
                height="auto"
              >
                {target.groupId === undefined && (
                  <InputSingleSelect
                    value={groupId === undefined ? "" : String(groupId)}
                    onValueChange={(v) =>
                      setGroupId(v === "" ? undefined : Number(v))
                    }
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
                )}
                <InputSingleSelect
                  value={groupKind}
                  onValueChange={(v) => {
                    const picked = target.kinds.find((kind) => kind === v);
                    if (picked) setGroupKind(picked);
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
                  if (period) update({ period });
                }}
                defaultOption={row.period}
                placeholder={t("row.period.title")}
                options={PERIODS.map((period) => ({
                  value: period,
                  title: t(`row.period.options.${period}.title`),
                  description: t(`row.period.options.${period}.description`),
                }))}
                disabled={busy}
              />
            </InputVertical>
            {shownError === "duplicate" && (
              <InputErrorText>{t("row.errors.duplicate")}</InputErrorText>
            )}
            <Section gap={1} alignItems="stretch" height="auto">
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
                  <InputVertical
                    title={t("row.cost.title")}
                    disabled={
                      row.costDollars === null && row.tokenThousands !== null
                    }
                    disabledTooltip={t("row.cost.locked")}
                  >
                    <InputCurrency
                      value={row.costDollars}
                      onChange={(costDollars) => update({ costDollars })}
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
                  <InputVertical
                    title={t("row.tokens.title")}
                    disabled={
                      row.tokenThousands === null && row.costDollars !== null
                    }
                    disabledTooltip={t("row.tokens.locked")}
                  >
                    <InputNumber
                      value={row.tokenThousands}
                      onChange={(tokenThousands) => update({ tokenThousands })}
                      min={1}
                      max={MAX_TOKEN_BUDGET_THOUSANDS}
                      nullOnClear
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
              {shownError && shownError !== "duplicate" ? (
                <InputErrorText>{t(`row.errors.${shownError}`)}</InputErrorText>
              ) : (
                <Text font="secondary-body" color="text-03">
                  {t(
                    ids.length > 0
                      ? "row.whenReached.blockModel.description"
                      : "row.whenReached.blockAll.description"
                  )}
                </Text>
              )}
            </Section>
            {usageLines && (
              <Divider title={t("modal.usage")} foldable>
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
                      onClick={() => void resetUsage()}
                    >
                      {t("row.resetUsage.label")}
                    </Button>
                  </Section>
                </Section>
              </Divider>
            )}
          </Modal.Body>
          <Modal.Footer>
            <BasicModalFooter
              left={
                limitId !== undefined && (
                  <Button
                    icon={SvgTrash}
                    prominence="tertiary"
                    variant="danger"
                    disabled={busy}
                    onClick={() => confirmDelete.toggle(true)}
                  >
                    {t("modal.delete")}
                  </Button>
                )
              }
              cancel={
                <Button prominence="secondary" onClick={onClose}>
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
      <confirmDelete.Provider>
        <ConfirmationModalLayout
          icon={SvgTrash}
          title={t("modal.deleteConfirm.title")}
          description={t("modal.deleteConfirm.description")}
          onClose={() => confirmDelete.toggle(false)}
          twoTone={false}
          cancelLabel={t("card.cancel")}
          submit={
            <Button
              variant="danger"
              disabled={busy}
              onClick={() => void remove()}
            >
              {t("modal.delete")}
            </Button>
          }
        />
      </confirmDelete.Provider>
    </>
  );
}
