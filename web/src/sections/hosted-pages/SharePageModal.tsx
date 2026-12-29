"use client";

import { useState } from "react";
import useSWR from "swr";
import { useFormatter, useTranslations } from "next-intl";
import type {
  HostedPageShareRequest,
  HostedPageShares,
} from "@onyx-ai/shared/api";
import {
  Button,
  Card,
  CopyButton,
  MessageCard,
  Modal,
  RowAction,
  Text,
  useModal,
} from "@opal/components";
import { SvgShare, SvgUser, SvgUserManage, SvgUsers } from "@opal/icons";
import { InputPadder, Section, toast } from "@opal/layouts";
import { escapeMarkdown, markdown } from "@opal/utils";
import useShareableGroups from "@/hooks/useShareableGroups";
import useShareableUsers from "@/hooks/useShareableUsers";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { useHostedPageRoleLabel } from "@/lib/hostedPages/hooks";
import {
  hostedPagePath,
  hostedPageShareKey,
  hostedPageShareName,
  removeHostedPageShare,
  setHostedPageShare,
  type HostedPageShare,
  type HostedPageShareTarget,
} from "@/lib/hostedPages/svc";
import { SharePermissionMenu } from "@/lib/permissions/components";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useUser } from "@/providers/UserProvider";
import {
  ShareAccessTable,
  type ShareAccessTableRow,
} from "@/sections/modals/ShareAccessTable";
import { SharePeoplePicker } from "@/sections/modals/SharePeoplePicker";

type ShareRole = HostedPageShareRequest["role"];
type NewPageShare = HostedPageShare & { role: ShareRole };

const NEW_SHARE_ROLE: ShareRole = "VIEWER";

interface FailedChange {
  share: HostedPageShare;
  reason: unknown;
}

interface SharePageModalProps {
  artifactId: string;
  /** The page's name, for the title. */
  name: string;
  ownerEmail: string;
  /** Called after a save that changed a share. */
  onSaved?: () => void;
}

/** The share dialog of the user's own hosted page. Changes wait for Save.
 * Mount it in a `useCreateModal` `Provider`, outside the page's SWR cache. */
export default function SharePageModal({
  artifactId,
  name,
  ownerEmail,
  onSaved,
}: SharePageModalProps) {
  const t = useTranslations("chat.hostedPage");
  const format = useFormatter();
  const roleLabel = useHostedPageRoleLabel();
  const modal = useModal();
  const { user: currentUser } = useUser();
  const {
    data: shares,
    error,
    mutate,
  } = useSWR<HostedPageShares, Error>(
    SWR_KEYS.hostedPageShares(artifactId),
    errorHandlingFetcher
  );
  const { data: users, error: usersError } = useShareableUsers({
    includeApiKeys: false,
  });
  // Empty below the Enterprise plan, which has no user groups.
  const { data: groups, error: groupsError } = useShareableGroups();
  // A deployment can keep its user list from users who are not admins.
  const pickerError: unknown = usersError ?? groupsError;
  const [added, setAdded] = useState<NewPageShare[]>([]);
  const [removed, setRemoved] = useState<ReadonlySet<string>>(new Set());
  const [saving, setSaving] = useState(false);

  // The changes apply to the shares as the server has them now, so a read
  // in the background keeps them.
  const saved: HostedPageShare[] = shares
    ? [...shares.users, ...shares.groups]
    : [];
  const savedKeys = new Set(saved.map(hostedPageShareKey));
  const toAdd = added.filter(
    (share) => !savedKeys.has(hostedPageShareKey(share))
  );
  const toRemove = saved.filter((share) =>
    removed.has(hostedPageShareKey(share))
  );
  const shown = [
    ...saved.filter((share) => !removed.has(hostedPageShareKey(share))),
    ...toAdd,
  ];
  const isDirty = toAdd.length > 0 || toRemove.length > 0;

  const withoutKey = (keys: ReadonlySet<string>, key: string) =>
    new Set([...keys].filter((other) => other !== key));

  // Each change drops the opposite one of the same share, so a share that
  // the server lost or got since cannot leave a change that does nothing.
  function add(share: NewPageShare) {
    const key = hostedPageShareKey(share);
    setRemoved((current) => withoutKey(current, key));
    if (savedKeys.has(key)) return;
    setAdded((current) => [
      ...current.filter((other) => hostedPageShareKey(other) !== key),
      share,
    ]);
  }

  function remove(target: HostedPageShareTarget) {
    const key = hostedPageShareKey(target);
    setAdded((current) =>
      current.filter((share) => hostedPageShareKey(share) !== key)
    );
    if (savedKeys.has(key)) setRemoved((current) => new Set(current).add(key));
  }

  async function save() {
    setSaving(true);
    const changes = [
      ...toAdd.map((share) => ({
        share,
        request: setHostedPageShare(artifactId, share, share.role),
      })),
      ...toRemove.map((share) => ({
        share,
        request: removeHostedPageShare(artifactId, share),
      })),
    ];
    const results = await Promise.allSettled(
      changes.map((change) => change.request)
    );
    const failures: FailedChange[] = [];
    results.forEach((result, index) => {
      const change = changes[index];
      if (result.status === "rejected" && change)
        failures.push({ share: change.share, reason: result.reason });
    });
    // Also after a failure: the other changes of the same save are in.
    await mutate();
    if (failures.length < changes.length) onSaved?.();
    setSaving(false);
    const [failure] = failures;
    if (!failure) {
      toast.success(t("shareModal.saved"));
      modal.toggle(false);
      return;
    }
    // The draft keeps only the changes that failed, for the next Save.
    const failedKeys = new Set(
      failures.map(({ share }) => hostedPageShareKey(share))
    );
    setAdded((current) =>
      current.filter((share) => failedKeys.has(hostedPageShareKey(share)))
    );
    setRemoved(
      (current) => new Set([...current].filter((key) => failedKeys.has(key)))
    );
    toast.error(fetchErrorDetail(failure.reason) ?? t("shareModal.saveError"), {
      description: t("shareModal.saveFailedFor", {
        names: format.list(
          failures.map(({ share }) => hostedPageShareName(share))
        ),
      }),
    });
  }

  const rows: ShareAccessTableRow[] = [
    {
      id: "owner",
      name: t("shareModal.ownerRow.title", { email: ownerEmail }),
      icon: SvgUser,
      trailing: (
        <RowAction icon={SvgUserManage}>{roleLabel("OWNER")}</RowAction>
      ),
    },
    ...shown.map((share): ShareAccessTableRow => {
      const sharedWith = hostedPageShareName(share);
      return {
        id: hostedPageShareKey(share),
        name: sharedWith,
        icon: "user_id" in share ? SvgUser : SvgUsers,
        // With no `onChange`, the menu shows the role and offers only the
        // removal.
        trailing: (
          <SharePermissionMenu
            ariaLabel={t("shareModal.accessMenu.label", { name: sharedWith })}
            value={share.role}
            options={[{ value: share.role, label: roleLabel(share.role) }]}
            onRemove={saving ? undefined : () => remove(share)}
            layout="row"
          />
        ),
      };
    }),
  ];
  const userIds = shown.flatMap((share) =>
    "user_id" in share ? [share.user_id] : []
  );
  const groupIds = shown.flatMap((share) =>
    "group_id" in share ? [share.group_id] : []
  );

  return (
    <Modal
      open={modal.isOpen}
      onOpenChange={(open) => {
        if (!saving) modal.toggle(open);
      }}
    >
      <Modal.Content width="md" height="lg" maxHeight="80dvh">
        <Modal.Header
          icon={SvgShare}
          title={markdown(
            t("shareModal.title", { name: escapeMarkdown(name) })
          )}
          onClose={saving ? undefined : () => modal.toggle(false)}
        />
        <Modal.Body padding={2}>
          {!shares ? (
            <InputPadder>
              <Section height="auto" padding={6}>
                <Text as="p" color="text-03" font="secondary-body">
                  {error
                    ? (fetchErrorDetail(error) ?? t("shareModal.loadError"))
                    : t("shareModal.loading")}
                </Text>
              </Section>
            </InputPadder>
          ) : (
            <Card padding={2}>
              <Section gap={2} height="auto" alignItems="stretch">
                <SharePeoplePicker
                  focusOnMount
                  disabled={saving}
                  users={users ?? []}
                  groups={groups ?? []}
                  ownerUserId={currentUser?.id}
                  sharedUserIds={userIds}
                  sharedGroupIds={groupIds}
                  onAddUser={(user) =>
                    add({
                      user_id: user.id,
                      email: user.email,
                      role: NEW_SHARE_ROLE,
                    })
                  }
                  onAddGroup={(group) =>
                    add({
                      group_id: group.id,
                      name: group.name,
                      role: NEW_SHARE_ROLE,
                    })
                  }
                  onRemoveUser={(userId) => remove({ user_id: userId })}
                  onRemoveGroup={(groupId) => remove({ group_id: groupId })}
                  placeholder={t("shareModal.addPeople.placeholder", {
                    groups: (groups ?? []).length > 0 ? "yes" : "no",
                  })}
                />
                {!!pickerError && (
                  <MessageCard
                    variant="error"
                    role="alert"
                    outerPadding={1}
                    innerPadding={1}
                    title={t("shareModal.addPeople.loadError")}
                    description={fetchErrorDetail(pickerError) ?? undefined}
                  />
                )}
                <ShareAccessTable
                  label={t("shareModal.people.label")}
                  rows={rows}
                />
              </Section>
            </Card>
          )}
        </Modal.Body>
        {/* In the footer, so the list cannot scroll the warning away. */}
        <Modal.Footer flexDirection="column" alignItems="stretch">
          {toAdd.length > 0 && (
            <MessageCard
              variant="warning"
              role="status"
              outerPadding={1}
              innerPadding={1}
              title={t("shareModal.dataWarning.title")}
              description={t("shareModal.dataWarning.description")}
            />
          )}
          <Section flexDirection="row" justifyContent="between" height="fit">
            <CopyButton
              prominence="secondary"
              getCopyText={() =>
                `${window.location.origin}${hostedPagePath(artifactId)}`
              }
            >
              {t("copyLinkItem.title")}
            </CopyButton>
            <Section flexDirection="row" gap={2} width="auto" height="auto">
              <Button
                prominence="secondary"
                disabled={saving}
                onClick={() => modal.toggle(false)}
              >
                {t("shareModal.cancelButton.label")}
              </Button>
              <Button disabled={!isDirty || saving} onClick={() => void save()}>
                {t("shareModal.saveButton.label")}
              </Button>
            </Section>
          </Section>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
