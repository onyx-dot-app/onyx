"use client";

import type { MinimalUserSnapshot } from "@onyx-ai/shared/api";
import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  InputMultiComboBox,
  type SelectOption,
  type TagItem,
} from "@opal/components";
import { SvgUser, SvgUsers } from "@opal/icons";

import type { MinimalUserGroupSnapshot } from "@/hooks/useShareableGroups";

// Option values carry the share kind, since user and group ids overlap.
const USER_OPTION_PREFIX = "user:";
const GROUP_OPTION_PREFIX = "group:";

export interface SharePeoplePickerProps {
  users: MinimalUserSnapshot[];
  /** The groups the viewer may share with. Empty hides groups. */
  groups: MinimalUserGroupSnapshot[];
  sharedUserIds: string[];
  sharedGroupIds: number[];
  /** Shows as selected and cannot be removed: the owner has its own row. */
  ownerUserId?: string | null;
  ownerGroupId?: number | null;
  /** Shared people the viewer cannot remove: their tags are locked. */
  lockedUserIds?: string[];
  lockedGroupIds?: number[];
  onAddUser: (user: MinimalUserSnapshot) => void;
  onAddGroup: (group: MinimalUserGroupSnapshot) => void;
  onRemoveUser: (userId: string) => void;
  onRemoveGroup: (groupId: number) => void;
  disabled?: boolean;
  focusOnMount?: boolean;
  /** The field's text, when the picker offers fewer than users, groups and
   * accounts. */
  placeholder?: string;
  /** Why a user cannot be added now: the option is off, with this tooltip. */
  userBlockedReason?: (userId: string) => string | undefined;
}

/**
 * The add-people field of a share dialog. Shared people show as selected
 * options; the dialog lists them in its people table, and picking one again
 * removes the share.
 */
export function SharePeoplePicker({
  users,
  groups,
  sharedUserIds,
  sharedGroupIds,
  ownerUserId,
  ownerGroupId,
  lockedUserIds = [],
  lockedGroupIds = [],
  onAddUser,
  onAddGroup,
  onRemoveUser,
  onRemoveGroup,
  disabled = false,
  focusOnMount = false,
  placeholder,
  userBlockedReason,
}: SharePeoplePickerProps) {
  const t = useTranslations("chat.modals.share");
  const tAgents = useTranslations("agents.modals");
  const [query, setQuery] = useState("");

  const ownerTooltip = tAgents("shareAgent.ownerOption.disabledTooltip");
  const lockedValues = new Set([
    `${USER_OPTION_PREFIX}${ownerUserId}`,
    `${GROUP_OPTION_PREFIX}${ownerGroupId}`,
    ...lockedUserIds.map((id) => `${USER_OPTION_PREFIX}${id}`),
    ...lockedGroupIds.map((id) => `${GROUP_OPTION_PREFIX}${id}`),
  ]);
  const sharedUsers = new Set(sharedUserIds);
  const options: SelectOption[] = [
    ...users.map((user) => {
      const blocked =
        user.id === ownerUserId
          ? ownerTooltip
          : sharedUsers.has(user.id)
            ? undefined
            : userBlockedReason?.(user.id);
      const value = `${USER_OPTION_PREFIX}${user.id}`;
      return {
        value,
        title: user.email,
        icon: SvgUser,
        ...(blocked && { disabled: true, tooltip: blocked }),
        // A shared user the viewer cannot remove stays picked.
        ...(!blocked && lockedValues.has(value) && { disabled: true }),
      };
    }),
    ...groups.map((group) => ({
      value: `${GROUP_OPTION_PREFIX}${group.id}`,
      title: group.name,
      description: t("addPeople.groupSuggestion.description"),
      icon: SvgUsers,
      ...(group.id === ownerGroupId
        ? { disabled: true, tooltip: ownerTooltip }
        : lockedValues.has(`${GROUP_OPTION_PREFIX}${group.id}`) && {
            disabled: true,
          }),
    })),
  ];

  // Only people in the option list: the field flags a tag outside its
  // options as an error, and a viewer who cannot share with groups still
  // sees the existing group shares in the table.
  const pickedValues = new Set([
    ...(ownerUserId ? [`${USER_OPTION_PREFIX}${ownerUserId}`] : []),
    ...(ownerGroupId != null ? [`${GROUP_OPTION_PREFIX}${ownerGroupId}`] : []),
    ...sharedUserIds.map((id) => `${USER_OPTION_PREFIX}${id}`),
    ...sharedGroupIds.map((id) => `${GROUP_OPTION_PREFIX}${id}`),
  ]);
  const tags: TagItem[] = options
    .filter((option) => pickedValues.has(option.value))
    .map((option) => ({
      id: option.value,
      label: option.title,
      locked: lockedValues.has(option.value),
    }));

  function pick(value: string) {
    if (value.startsWith(USER_OPTION_PREFIX)) {
      const userId = value.slice(USER_OPTION_PREFIX.length);
      const user = users.find((candidate) => candidate.id === userId);
      if (user) onAddUser(user);
      return;
    }
    const groupId = Number(value.slice(GROUP_OPTION_PREFIX.length));
    const group = groups.find((candidate) => candidate.id === groupId);
    if (group) onAddGroup(group);
  }

  function unpick(value: string) {
    if (lockedValues.has(value)) return;
    if (value.startsWith(USER_OPTION_PREFIX)) {
      onRemoveUser(value.slice(USER_OPTION_PREFIX.length));
      return;
    }
    onRemoveGroup(Number(value.slice(GROUP_OPTION_PREFIX.length)));
  }

  return (
    <InputMultiComboBox
      focusOnMount={focusOnMount}
      disabled={disabled}
      value={query}
      onChange={setQuery}
      onAdd={() => undefined}
      tags={tags}
      showTags={false}
      options={options}
      onSelectOption={(option) => pick(option.value)}
      onRemoveTag={unpick}
      placeholder={placeholder ?? t("addPeople.searchInput.placeholder")}
    />
  );
}
