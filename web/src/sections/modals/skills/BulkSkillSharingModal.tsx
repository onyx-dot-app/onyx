"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  Divider,
  MessageCard,
  Modal,
  Text,
} from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgBlocks, SvgOrganization, SvgUser, SvgUsers } from "@opal/icons";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import useShareableUsers from "@/hooks/useShareableUsers";
import useShareableGroups from "@/hooks/useShareableGroups";
import type {
  CustomSkill,
  SkillInstallationPolicy,
  SkillSharePermission,
} from "@/lib/skills/types";
import type { PluginShareUpdatePayload } from "@/lib/skills/api";
import {
  fromPolicyChoice,
  isPolicyChoice,
  type PolicyChoice,
} from "@/lib/skills/installationPolicy";
import {
  useOrganizationLibraryDefault,
  usePolicyOptions,
  useSharingAllowed,
} from "@/lib/skills/hooks";
import SharingOffNotice from "@/sections/modals/skills/SharingOffNotice";
import { SharePeoplePicker } from "@/sections/modals/SharePeoplePicker";
import {
  ShareAccessTable,
  ShareScopeRow,
} from "@/sections/modals/ShareAccessTable";
import { useSharePermissionOptions } from "@/sections/modals/shareAccessConstants";
import type {
  ShareDraftGroupShare,
  ShareDraftUserShare,
} from "@/sections/modals/shareDraftState";
import { SharePermissionMenu } from "@/lib/permissions/components";
import {
  canChangeOrganizationAccess,
  companyPolicyLevels,
  hiddenAfterBulkPublish,
} from "@/lib/skills/sharing";

const KEEP = "KEEP";

/** The strings that name the rows, as "skill" or "plugin". The skill strings
 * hold every key of the plugin strings. */
export type BulkNounCopy = ReturnType<typeof useTranslations<"plugins.bulk">>;

interface BulkSkillSharingModalProps {
  /** @default the skill strings */
  nounCopy?: BulkNounCopy;
  /** The selected skills. */
  items: readonly CustomSkill[];
  open: boolean;
  saving: boolean;
  onClose: () => void;
  onSave: (sharing: PluginShareUpdatePayload) => Promise<void>;
}

export default function BulkSkillSharingModal({
  nounCopy: givenNounCopy,
  items,
  open,
  saving,
  onClose,
  onSave,
}: BulkSkillSharingModalProps) {
  const bulkCopy = useTranslations("skills.bulk");
  const nounCopy = givenNounCopy ?? bulkCopy;
  const shareCopy = useTranslations("skills.modals.share");
  const defaultAccessCopy = useTranslations(
    "admin.skillPublishing.defaultAccess"
  );
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  const count = items.length;
  // The API rejects an organization access change the caller may not make.
  const canChangeOrgAccess = items.every((item) =>
    canChangeOrganizationAccess(item, isOrganizationManager)
  );
  const sharingAllowed = useSharingAllowed();
  // The server's answer for each private skill: only a private skill
  // publishes, and a set with none publishes nothing.
  const publishActions = new Set(
    items
      .filter((item) => item.published_version_number === null)
      .map((item) => item.publish_action)
  );
  const publishOff = publishActions.has("off");
  const publishWarning =
    publishActions.size === 0
      ? null
      : !publishActions.has("review")
        ? "publishWarning.description"
        : publishActions.has("publish")
          ? "publishWarning.mixedDescription"
          : "publishWarning.reviewDescription";
  // The parent keeps this modal mounted; fetch only while it is open.
  const { data: users } = useShareableUsers({
    includeApiKeys: true,
    enabled: open,
  });
  const { data: groups } = useShareableGroups(open, Permission.MANAGE_PLUGINS);
  // Publishing is one-way, so bulk can publish but never make skills private.
  const [stagedScope, setScope] = useState<"KEEP" | "PUBLIC">("KEEP");
  // A selection that loses organization access drops a staged publish.
  const scope = canChangeOrgAccess ? stagedScope : "KEEP";
  const [policy, setPolicy] = useState<typeof KEEP | PolicyChoice>(KEEP);
  const companyOptions = usePolicyOptions({
    levels: companyPolicyLevels(
      scope === "PUBLIC" ||
        items.some((item) => item.public_permission !== null),
      policy === KEEP ? null : fromPolicyChoice(policy)
    ),
    inherit: { scope: "skill", policy: null },
  });
  // A publish moves a private skill to the Organization library, so a skill
  // with no own setting then follows its Default Access. Members cannot read
  // it.
  const {
    data: libraryDefault,
    error: libraryDefaultError,
    mutate: refreshLibraryDefault,
  } = useOrganizationLibraryDefault(
    open &&
      isOrganizationManager &&
      canChangeOrgAccess &&
      items.some((item) => item.public_permission === null)
  );
  // Null while the outcome depends on a default that is not loaded.
  const hiddenCount =
    scope === "PUBLIC"
      ? hiddenAfterBulkPublish(
          items,
          policy === KEEP ? undefined : fromPolicyChoice(policy),
          isOrganizationManager ? libraryDefault?.installation_policy : null
        )
      : 0;
  const permissionOptions = useSharePermissionOptions();
  const [userShares, setUserShares] = useState<
    ShareDraftUserShare<SkillSharePermission>[]
  >([]);
  const [groupShares, setGroupShares] = useState<
    ShareDraftGroupShare<SkillSharePermission>[]
  >([]);
  const changed =
    scope !== "KEEP" ||
    policy !== KEEP ||
    userShares.length > 0 ||
    groupShares.length > 0;

  // The parent keeps this modal mounted, so a generic close (X, backdrop)
  // keeps the staged edits. Cancel and a submitted save discard them.
  function reset() {
    setScope("KEEP");
    setPolicy(KEEP);
    setUserShares([]);
    setGroupShares([]);
  }

  function removeUser(userId: string) {
    setUserShares((shares) =>
      shares.filter((share) => share.user.id !== userId)
    );
  }

  function removeGroup(groupId: number) {
    setGroupShares((shares) =>
      shares.filter((share) => share.group_id !== groupId)
    );
  }

  async function save() {
    const sharing: PluginShareUpdatePayload = {};
    if (scope === "PUBLIC") sharing.public_permission = "VIEWER";
    if (policy !== KEEP) sharing.installation_policy = fromPolicyChoice(policy);
    if (userShares.length)
      sharing.user_shares = userShares.map((share) => ({
        user_id: share.user.id,
        permission: share.permission,
      }));
    if (groupShares.length)
      sharing.group_shares = groupShares.map((share) => ({
        group_id: share.group_id,
        permission: share.permission,
      }));
    await onSave(sharing);
    reset();
  }

  return (
    <Modal
      open={open}
      onOpenChange={(isOpen) => {
        if (!isOpen && !saving) onClose();
      }}
    >
      <Modal.Content width="md" height="fit">
        <Modal.Header
          icon={SvgBlocks}
          title={nounCopy("shareTitle", { count })}
          description={nounCopy("shareDescription")}
          onClose={() => {
            if (!saving) onClose();
          }}
        />
        <Modal.Body padding={2}>
          <Card padding={2}>
            <Section gap={2} height="auto" alignItems="stretch">
              {!sharingAllowed && <SharingOffNotice />}
              <SharePeoplePicker
                disabled={saving || !sharingAllowed}
                users={users ?? []}
                groups={groups ?? []}
                sharedUserIds={userShares.map((share) => share.user.id)}
                sharedGroupIds={groupShares.map((share) => share.group_id)}
                onAddUser={(user) =>
                  setUserShares((shares) => [
                    ...shares,
                    { user, permission: "VIEWER" },
                  ])
                }
                onAddGroup={(group) =>
                  setGroupShares((shares) => [
                    ...shares,
                    {
                      group_id: group.id,
                      group_name: group.name,
                      permission: "VIEWER",
                    },
                  ])
                }
                onRemoveUser={removeUser}
                onRemoveGroup={removeGroup}
              />
              <ShareScopeRow
                icon={scope === "PUBLIC" ? SvgOrganization : SvgUsers}
                scopeMenu={
                  <SharePermissionMenu
                    value={scope}
                    onChange={setScope}
                    ariaLabel={shareCopy("accessTitle")}
                    disabled={saving || !canChangeOrgAccess}
                    showTriggerIcon={false}
                    width="fit"
                    options={[
                      {
                        value: "KEEP",
                        label: bulkCopy("unchanged"),
                        icon: SvgUsers,
                      },
                      {
                        value: "PUBLIC",
                        label: bulkCopy("everyone"),
                        icon: SvgOrganization,
                      },
                    ]}
                    layout="row"
                  />
                }
                accessMenu={
                  isOrganizationManager ? (
                    <SharePermissionMenu
                      value={policy}
                      onChange={(value) => {
                        if (value === KEEP || isPolicyChoice(value))
                          setPolicy(value);
                      }}
                      ariaLabel={shareCopy("installation.title")}
                      disabled={saving}
                      options={[
                        {
                          value: KEEP,
                          label: bulkCopy("unchanged"),
                          shortLabel: bulkCopy("installUnchanged"),
                        },
                        ...companyOptions.map((option) => ({
                          value: option.value,
                          label: option.title,
                          description: option.description,
                        })),
                      ]}
                      layout="row"
                    />
                  ) : undefined
                }
              />
              {scope === "PUBLIC" && publishOff && (
                <MessageCard
                  variant="error"
                  outerPadding={1}
                  innerPadding={1}
                  title={shareCopy("publishOff.title")}
                  description={nounCopy("publishOff.description")}
                />
              )}
              {hiddenCount === null && libraryDefaultError ? (
                <MessageCard
                  variant="error"
                  outerPadding={1}
                  innerPadding={1}
                  title={defaultAccessCopy("loadFailed")}
                  description={shareCopy("defaultAccessError.description")}
                  rightChildren={
                    <Button
                      prominence="secondary"
                      onClick={() => void refreshLibraryDefault()}
                    >
                      {defaultAccessCopy("retry")}
                    </Button>
                  }
                />
              ) : (
                scope === "PUBLIC" &&
                !publishOff &&
                publishWarning && (
                  <MessageCard
                    variant="warning"
                    outerPadding={1}
                    innerPadding={1}
                    title={bulkCopy("publishWarning.title")}
                    description={
                      hiddenCount === null
                        ? shareCopy("loading.message")
                        : hiddenCount > 0 &&
                            publishWarning === "publishWarning.description"
                          ? nounCopy("publishWarning.hiddenDescription", {
                              count: hiddenCount,
                            })
                          : nounCopy(publishWarning)
                    }
                  />
                )
              )}

              {(userShares.length > 0 || groupShares.length > 0) && (
                <>
                  <Divider paddingParallel={0} paddingPerpendicular={0} />
                  <ShareAccessTable
                    label={shareCopy("peopleTitle")}
                    rows={[
                      ...userShares.map((share) => ({
                        id: `user:${share.user.id}`,
                        name: share.user.email,
                        icon: SvgUser,
                        trailing: (
                          <SharePermissionMenu
                            ariaLabel={shareCopy("permissionMenu.ariaLabel", {
                              name: share.user.email,
                            })}
                            disabled={saving}
                            onChange={(next) =>
                              setUserShares((shares) =>
                                shares.map((current) =>
                                  current.user.id === share.user.id
                                    ? { ...current, permission: next }
                                    : current
                                )
                              )
                            }
                            onRemove={() => removeUser(share.user.id)}
                            options={permissionOptions}
                            value={share.permission}
                            layout="row"
                          />
                        ),
                      })),
                      ...groupShares.map((share) => ({
                        id: `group:${share.group_id}`,
                        name: share.group_name,
                        icon: SvgUsers,
                        trailing: (
                          <SharePermissionMenu
                            ariaLabel={shareCopy("permissionMenu.ariaLabel", {
                              name: share.group_name,
                            })}
                            disabled={saving}
                            onChange={(next) =>
                              setGroupShares((shares) =>
                                shares.map((current) =>
                                  current.group_id === share.group_id
                                    ? { ...current, permission: next }
                                    : current
                                )
                              )
                            }
                            onRemove={() => removeGroup(share.group_id)}
                            options={permissionOptions}
                            value={share.permission}
                            layout="row"
                          />
                        ),
                      })),
                    ]}
                  />
                </>
              )}
              <Text as="p" font="secondary-body" color="text-03">
                {nounCopy("addAccessDescription")}
              </Text>
            </Section>
          </Card>
        </Modal.Body>
        <Modal.Footer>
          <Button
            prominence="secondary"
            disabled={saving}
            onClick={() => {
              reset();
              onClose();
            }}
          >
            {shareCopy("cancelButton.label")}
          </Button>
          <Button
            disabled={
              !changed ||
              saving ||
              hiddenCount === null ||
              (scope === "PUBLIC" && publishOff)
            }
            onClick={() => void save()}
          >
            {nounCopy("apply", { count })}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
