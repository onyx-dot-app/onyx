"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, Card, Divider, Modal, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgUser, SvgUsers } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import type { Permission } from "@/lib/types";
import useShareableUsers from "@/hooks/useShareableUsers";
import useShareableGroups from "@/hooks/useShareableGroups";
import { SharePermissionMenu } from "@/lib/permissions/components";
import { SharePeoplePicker } from "@/sections/modals/SharePeoplePicker";
import { ShareAccessTable } from "@/sections/modals/ShareAccessTable";
import {
  useSharePermissionOptions,
  type ShareAccessPermission,
} from "@/sections/modals/shareAccessConstants";
import type {
  ShareDraftGroupShare,
  ShareDraftUserShare,
} from "@/sections/modals/shareDraftState";

/** The people and groups that a bulk sharing dialog adds. */
export interface BulkShares {
  userShares: ShareDraftUserShare<ShareAccessPermission>[];
  groupShares: ShareDraftGroupShare<ShareAccessPermission>[];
}

interface BulkSharingModalProps {
  icon: IconFunctionComponent;
  title: string;
  description: string;
  open: boolean;
  saving: boolean;
  onClose: () => void;
  /** The permission whose groups the picker offers. */
  groupPermission: Permission;
  /** Above the picker, such as the notice that sharing is off. */
  notice?: ReactNode;
  pickerDisabled?: boolean;
  addAccessDescription: string;
  /** The access fields under the people. */
  children: ReactNode;
  /** A field of `children` is not Unchanged. */
  settingsChanged: boolean;
  applyLabel: string;
  applyDisabled?: boolean;
  /** Sets the fields of `children` back to Unchanged. */
  onReset: () => void;
  /** True when the request came back, so the dialog clears its edits. */
  onSave: (shares: BulkShares) => Promise<boolean>;
}

/** The frame of a bulk sharing dialog: people and groups to add, then the
 * access fields of the rows. */
export default function BulkSharingModal({
  icon,
  title,
  description,
  open,
  saving,
  onClose,
  groupPermission,
  notice,
  pickerDisabled = false,
  addAccessDescription,
  children,
  settingsChanged,
  applyLabel,
  applyDisabled = false,
  onReset,
  onSave,
}: BulkSharingModalProps) {
  const shareCopy = useTranslations("skills.modals.share");
  const permissionOptions = useSharePermissionOptions();
  // The parent keeps this modal mounted; fetch only while it is open.
  const { data: users } = useShareableUsers({
    includeApiKeys: true,
    enabled: open,
  });
  const { data: groups } = useShareableGroups(open, groupPermission);
  const [userShares, setUserShares] = useState<BulkShares["userShares"]>([]);
  const [groupShares, setGroupShares] = useState<BulkShares["groupShares"]>([]);
  const changed =
    settingsChanged || userShares.length > 0 || groupShares.length > 0;

  // The parent keeps this modal mounted, so a generic close (X, backdrop)
  // keeps the staged edits. Cancel and a submitted save discard them.
  function reset() {
    onReset();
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
    // A request that failed as a whole keeps the edits for another try.
    if (await onSave({ userShares, groupShares })) reset();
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
          icon={icon}
          title={title}
          description={description}
          onClose={() => {
            if (!saving) onClose();
          }}
        />
        <Modal.Body padding={2}>
          <Card padding={2}>
            <Section gap={2} height="auto" alignItems="stretch">
              {notice}
              <SharePeoplePicker
                disabled={saving || pickerDisabled}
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
              <Text as="p" font="secondary-body" color="text-03">
                {addAccessDescription}
              </Text>
              <Divider paddingParallel={0} paddingPerpendicular={0} />
              {children}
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
            disabled={!changed || saving || applyDisabled}
            onClick={() => void save()}
          >
            {applyLabel}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
