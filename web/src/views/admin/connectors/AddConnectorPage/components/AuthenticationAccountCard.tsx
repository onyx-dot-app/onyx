"use client";

import { useRef, useState } from "react";
import { getSourceMetadata } from "@/lib/connectors/utils";
import { useTranslations } from "next-intl";
import { Disabled } from "@opal/core";
import {
  Button,
  Card,
  Divider,
  Modal,
  SelectCard,
  Text,
  Tooltip,
} from "@opal/components";
import {
  Content,
  ContentAction,
  KeyValue,
  Section,
  toast,
} from "@opal/layouts";
import {
  SvgArrowRightCircle,
  SvgCheckSquare,
  SvgChevronDown,
  SvgChevronUp,
  SvgEdit,
  SvgLinkedDots,
  SvgTrash,
  SvgUserKey,
} from "@opal/icons";
import type {
  CredentialCheckReport,
  CredentialSharing,
  CredentialSpecField,
  SimilarCredential,
} from "@/lib/credentials/types";
import { useCredentialFieldCopy } from "@/lib/credentials/hooks";
import {
  ShareAccountSelect,
  shareAccountPayload,
  shareAccountValues,
  type ShareAccountFormValues,
} from "@/lib/credentials/components/ShareAccountField";
import { getCredentialDetails } from "@/lib/credentials/utils";
import type { ConfigurableSources } from "@/lib/connectors/types/source";
import { formatDateLog, formatDateTimeLog } from "@/lib/dateUtils";
import { escapeMarkdown, markdown } from "@opal/utils";
import { useUser } from "@/providers/UserProvider";

interface AuthenticationAccountCardProps {
  /** The saved account this card shows. */
  credential: SimilarCredential;
  /** The source being set up; it gives the card its icon. */
  source: ConfigurableSources;
  /** The source's display name, shown beside the account's name. */
  sourceName: string;
  /** Whether the connector will use this account. */
  selected: boolean;
  /**
   * Whether the account can be picked: it works in the realm the form names,
   * and the user may use it. One that cannot is disabled.
   */
  selectable: boolean;
  /**
   * Marks the pick with the "Selected" label only, not the selected card
   * style, as in the folded account section.
   */
  quietSelection?: boolean;
  /** Called when the user picks this account. */
  onSelect: () => void;
  /** Called when the user picks the selected account again, to drop it. */
  onDeselect: () => void;
  /** Shown in place of the pick button on a card that shows an account rather than offers it. `null` shows nothing. */
  action?: React.ReactNode;
  /** Called once the user confirms the deletion. */
  onDelete: () => void;
  /** Whether the details below the header are open. */
  detailsOpen: boolean;
  /** Called when the chevron opens or closes the details. */
  onDetailsOpenChange: (open: boolean) => void;
  /** The account's stored check report, or null if it was never checked. */
  checkReport: CredentialCheckReport | null;
  /** Locks sharing with groups, which needs the Business plan. */
  groupsLocked: boolean;
  /**
   * Saves who may reuse the account, and its name when given; resolves to
   * what the server stored and rejects when the save fails.
   */
  onSaveAccount: (
    update: Pick<CredentialSharing, "admin_public" | "groups" | "name">
  ) => Promise<{ admin_public: boolean; groups?: number[] }>;
  /** Shows the action that changes the saved values in place. */
  onUpdateCredentials?: () => void;
}
/**
 * One saved account in the Authentication Account section. The whole card
 * picks the account, or drops it when it is already picked; the chevron
 * opens the details below it.
 */
export default function AuthenticationAccountCard({
  credential,
  source,
  sourceName,
  selected,
  selectable,
  quietSelection = false,
  onSelect,
  onDeselect,
  action,
  onDelete,
  detailsOpen,
  onDetailsOpenChange,
  checkReport,
  groupsLocked,
  onSaveAccount,
  onUpdateCredentials,
}: AuthenticationAccountCardProps) {
  const t = useTranslations("admin.connectorsList.add.account");
  const tCredentials = useTranslations("admin.credentials.delete");
  const tCredentialCopy = useTranslations("admin.credentials");
  const fieldCopy = useCredentialFieldCopy(source);
  const details = getCredentialDetails(credential, source);
  // A select stores its option's value; the card shows the option's title.
  function selectOptionTitle(
    field: CredentialSpecField,
    value: string
  ): string | undefined {
    if (field.kind !== "select") return undefined;
    const option = field.options.find((candidate) => candidate.value === value);
    return option && tCredentialCopy(`options.${option.label}`);
  }
  const { user } = useUser();
  const lastChecked: string | null = checkReport?.report?.checked_at ?? null;
  const checkedAt: string | null = lastChecked
    ? formatDateTimeLog(lastChecked)
    : null;

  const failedToRun: boolean = checkReport?.run_status === "failed_to_run";
  // What the server holds, and what the select shows: group edits stay
  // local until focus leaves the group picker.
  const [savedSharing, setSavedSharing] = useState<ShareAccountFormValues>(() =>
    shareAccountValues(credential)
  );
  const [sharing, setSharing] = useState<ShareAccountFormValues>(savedSharing);
  const [savingSharing, setSavingSharing] = useState<boolean>(false);
  const hasUnsavedSharing: boolean =
    JSON.stringify(sharing) !== JSON.stringify(savedSharing);

  // A refetch (e.g. someone else changed it) shows, unless an edit is open.
  const serverSharing: string = JSON.stringify({
    admin_public: credential.admin_public,
    groups: credential.groups ?? [],
  });
  // Only a new server value resets the select.
  const [shownServerSharing, setShownServerSharing] = useState(serverSharing);
  if (shownServerSharing !== serverSharing) {
    setShownServerSharing(serverSharing);
    if (!savingSharing && !hasUnsavedSharing) {
      const next = shareAccountValues(JSON.parse(serverSharing));
      setSavedSharing(next);
      setSharing(next);
    }
  }

  // A rename shows at once, until the list refetch brings the stored name.
  const [pendingName, setPendingName] = useState<string | null>(null);
  const [storedName, setStoredName] = useState(credential.name);
  if (storedName !== credential.name) {
    setStoredName(credential.name);
    setPendingName(null);
  }

  // Sharing and the name save through one route, one save at a time, without
  // locking the controls: a change made while a save runs waits, and the
  // waiting changes merge, so only the latest of each is sent next. Saves
  // therefore land in order, and only the newest decides what shows.
  const savedSharingRef = useRef<ShareAccountFormValues>(savedSharing);
  const saveInFlightRef = useRef<boolean>(false);
  const queuedSaveRef = useRef<{
    sharing: ShareAccountFormValues | null;
    name: string | null;
  } | null>(null);
  // Group edits not yet sent: they wait for the picker's blur, so a save
  // that lands meanwhile must not replace them.
  const unsentGroupEditsRef = useRef<boolean>(false);
  // Read fresh: a change can queue while a save is awaited.
  function waitingSave() {
    return queuedSaveRef.current;
  }
  async function saveAccount(change: {
    sharing?: ShareAccountFormValues;
    name?: string;
  }) {
    if (change.sharing) {
      unsentGroupEditsRef.current = false;
      setSharing(change.sharing);
    }
    if (change.name !== undefined) setPendingName(change.name);
    queuedSaveRef.current = {
      sharing: change.sharing ?? queuedSaveRef.current?.sharing ?? null,
      name: change.name ?? queuedSaveRef.current?.name ?? null,
    };
    if (saveInFlightRef.current) return;
    saveInFlightRef.current = true;
    setSavingSharing(true);
    while (queuedSaveRef.current !== null) {
      const target = queuedSaveRef.current;
      queuedSaveRef.current = null;
      try {
        // A rename alone sends the stored sharing, so it changes nothing else.
        const stored = await onSaveAccount({
          ...shareAccountPayload(target.sharing ?? savedSharingRef.current),
          ...(target.name !== null && { name: target.name }),
        });
        const storedSharing = shareAccountValues(stored);
        savedSharingRef.current = storedSharing;
        setSavedSharing(storedSharing);
        // A newer change, sent or not, keeps what the select shows.
        if (waitingSave()?.sharing == null && !unsentGroupEditsRef.current) {
          setSharing(storedSharing);
        }
      } catch {
        if (
          target.sharing &&
          waitingSave()?.sharing == null &&
          !unsentGroupEditsRef.current
        ) {
          setSharing(savedSharingRef.current);
        }
        if (target.sharing) toast.error(t("shareFailed.toast"));
        if (target.name !== null) {
          // A newer rename still waiting keeps showing.
          if (waitingSave()?.name == null) setPendingName(null);
          toast.error(t("renameFailed.toast"));
        }
      }
    }
    saveInFlightRef.current = false;
    setSavingSharing(false);
  }
  const [confirmingDelete, setConfirmingDelete] = useState<boolean>(false);

  const addedOn: string = formatDateLog(credential.time_created);

  // The creator, by display name where they set one. An account with no
  // creator shows no owner.
  const ownerName: string | null =
    credential.user_id === null
      ? null
      : (credential.user_personal_name ?? credential.user_email);
  // The account's name, which its editors can change in place; an unnamed
  // account shows who created it.
  const accountName: string =
    (pendingName ?? credential.name) ||
    credential.user_email ||
    t("untitled.label");
  const inUse: boolean = credential.usages.length > 0;
  const isOwnAccount: boolean =
    credential.is_owner ?? (user !== null && credential.user_id === user.id);
  // Only the owner may rename the account and change its sharing; anyone it
  // is shared with may only use it.
  const canEditAccount: boolean = isOwnAccount;

  // The control beside the chevron: a caller's own, else the pick state.
  function pickControl(): React.ReactNode {
    if (action !== undefined) return action;
    if (selected) {
      return (
        <Button
          variant="action"
          prominence="tertiary"
          rightIcon={SvgCheckSquare}
          tabIndex={-1}
        >
          {t("selected.label")}
        </Button>
      );
    }
    if (selectable) {
      // Repeats the card's own action, so it leaves the tab order.
      return (
        <Button
          prominence="tertiary"
          rightIcon={SvgArrowRightCircle}
          tabIndex={-1}
        >
          {t("useButton.label")}
        </Button>
      );
    }
    return (
      <div className="p-1.5">
        <Text font="secondary-body" color="text-03">
          {credential.usable
            ? t("unsupportedRealm.label")
            : t("unavailable.label")}
        </Text>
      </div>
    );
  }

  return (
    <>
      {confirmingDelete && (
        <Modal open onOpenChange={() => setConfirmingDelete(false)}>
          <Modal.Content width="sm" height="sm">
            <Modal.Header
              icon={SvgTrash}
              title={markdown(
                tCredentials("confirmTitle", {
                  name: escapeMarkdown(accountName),
                })
              )}
              onClose={() => setConfirmingDelete(false)}
            />
            <Modal.Body>
              <Text font="main-ui-body" color="text-03">
                {tCredentials("confirmBody.message")}
              </Text>
            </Modal.Body>
            <Modal.Footer>
              <Button
                prominence="secondary"
                onClick={() => setConfirmingDelete(false)}
              >
                {tCredentials("cancelButton.label")}
              </Button>
              <Button
                variant="danger"
                onClick={() => {
                  setConfirmingDelete(false);
                  onDelete();
                }}
              >
                {tCredentials("confirmButton.label")}
              </Button>
            </Modal.Footer>
          </Modal.Content>
        </Modal>
      )}

      <Disabled disabled={!selectable}>
        <SelectCard
          expandable
          expanded={detailsOpen}
          expandableContentHeight="full"
          state={selected && !quietSelection ? "selected" : "filled"}
          border="solid"
          rounding={4}
          padding={2}
          data-testid={`authentication-account-${credential.id}`}
          onClick={() => (selected ? onDeselect() : onSelect())}
          expandedContent={
            <Section padding={2} gap={2} width="full" alignItems="stretch">
              <Card border="none" padding={2} rounding={3}>
                <Section gap={3} alignItems="stretch" width="full">
                  <ContentAction
                    font="main-ui-action"
                    title={
                      failedToRun
                        ? t("failedToRun.title")
                        : checkedAt
                          ? t("lastTested.title", { date: checkedAt })
                          : t("notTested.title")
                    }
                    description={t("details.description")}
                    padding={0}
                    rightChildren={
                      <Section
                        flexDirection="row"
                        gap={1}
                        width="fit"
                        height="fit"
                      >
                        {onUpdateCredentials && (
                          <Button
                            prominence="tertiary"
                            icon={SvgEdit}
                            aria-label={t("updateButton.label")}
                            disabled={!isOwnAccount}
                            tooltip={
                              isOwnAccount
                                ? t("updateButton.tooltip")
                                : t("updateButton.notOwnerTooltip")
                            }
                            onClick={onUpdateCredentials}
                          />
                        )}
                        <Button
                          variant="danger"
                          prominence="internal"
                          icon={SvgTrash}
                          aria-label={t("deleteButton.label")}
                          // Only the owner may delete the account, and the
                          // server refuses one that connectors still use.
                          disabled={!isOwnAccount || inUse}
                          tooltip={
                            !isOwnAccount
                              ? t("deleteButton.notOwnerTooltip")
                              : inUse
                                ? t("deleteButton.inUseTooltip")
                                : undefined
                          }
                          onClick={() => setConfirmingDelete(true)}
                        />
                      </Section>
                    }
                  />
                  {details.method && (
                    <KeyValue
                      label={t("authenticationType.label")}
                      value={tCredentialCopy(
                        `methods.labels.${details.method.label}`
                      )}
                    />
                  )}
                  {details.fields.map(({ key, field, value }) => (
                    <KeyValue
                      key={key}
                      label={fieldCopy(key).title}
                      value={selectOptionTitle(field, value) ?? value}
                      mono={field.kind === "secret"}
                    />
                  ))}
                </Section>
              </Card>
              {/* The one place the flow edits a saved account's sharing. */}
              <>
                <Divider paddingParallel={2} paddingPerpendicular={0} />
                <Tooltip
                  tooltip={
                    canEditAccount ? undefined : t("shareLocked.tooltip")
                  }
                  align="follow"
                >
                  <div className="p-2">
                    <ShareAccountSelect
                      value={sharing}
                      onChange={(next) => {
                        // A new audience saves now; a group edit waits for
                        // focus to leave the group picker. "Admins & Groups"
                        // with no group is stored as "Admins", so it waits
                        // for its first group.
                        if (
                          next.share !== sharing.share &&
                          !(
                            next.share === "adminsAndGroups" &&
                            next.groups.length === 0
                          )
                        ) {
                          void saveAccount({ sharing: next });
                          return;
                        }
                        unsentGroupEditsRef.current = true;
                        setSharing(next);
                      }}
                      onGroupsBlur={() => {
                        if (hasUnsavedSharing) void saveAccount({ sharing });
                      }}
                      disabled={!canEditAccount}
                      onlyMeDisabledReason={
                        isOwnAccount ? undefined : t("onlyMeOwnerOnly.tooltip")
                      }
                      groupsLocked={groupsLocked}
                    />
                  </div>
                </Tooltip>
              </>
            </Section>
          }
        >
          <Section
            flexDirection="row"
            alignItems="stretch"
            gap={4}
            width="full"
          >
            {/* Stretched, and free to shrink beside the buttons, so a long
            name is cut at the column's edge rather than widening the card. */}
            <Section
              alignItems="stretch"
              gap={0}
              padding={2}
              width="full"
              className="min-w-0"
            >
              <Content
                font="main-ui-action"
                icon={getSourceMetadata(source).icon}
                title={accountName}
                // One line; a long name is cut, in full on hover.
                titleMaxLines={1}
                editable={canEditAccount}
                editTooltip={t("renameButton.tooltip")}
                // An empty name falls back to the creator's email.
                onTitleChange={(name) => void saveAccount({ name })}
                suffix={t("sourceSuffix", { source: sourceName })}
                description={t("addedOn.label", { date: addedOn })}
              />
              {/* One-sided padding, which Section's own padding overrides. */}
              <div className="flex flex-row gap-4 ps-5.5 pt-2">
                <Content
                  font="secondary-body"
                  icon={SvgLinkedDots}
                  title={t("usedBy.label", { count: credential.usages.length })}
                  titleColor="text-03"
                  width="fit"
                />
                {ownerName !== null && (
                  <Content
                    font="secondary-body"
                    icon={SvgUserKey}
                    title={
                      isOwnAccount
                        ? t("owner.you", { name: ownerName })
                        : ownerName
                    }
                    titleColor="text-03"
                    width="fit"
                  />
                )}
              </div>
              {/* Not `selectable`: a selected unusable account stays so. */}
              {!credential.usable && credential.refusal_reason !== null && (
                <div className="ps-5.5 pt-2">
                  <Text font="secondary-body" color="text-03">
                    {credential.refusal_reason}
                  </Text>
                </div>
              )}
            </Section>
            <Section
              alignItems="end"
              justifyContent="between"
              gap={1}
              width="fit"
            >
              {pickControl()}
              <Button
                icon={detailsOpen ? SvgChevronUp : SvgChevronDown}
                prominence="tertiary"
                tooltip={t("viewDetails.tooltip")}
                aria-label={
                  detailsOpen
                    ? t("collapseButton.ariaLabel")
                    : t("expandButton.ariaLabel")
                }
                aria-expanded={detailsOpen}
                onClick={(event) => {
                  // Opens the details; it does not pick the account.
                  event.stopPropagation();
                  onDetailsOpenChange(!detailsOpen);
                }}
              />
            </Section>
          </Section>
        </SelectCard>
      </Disabled>
    </>
  );
}
