"use client";

import type { MinimalUserSnapshot } from "@onyx-ai/shared/api";
import { useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { InputSingleComboBox } from "@opal/components";
import { Section } from "@opal/layouts";
import { MinimalUserGroupSnapshot } from "@/hooks/useShareableGroups";
import { PersonaOwnerGroup } from "@/lib/agents/types";

import { Text } from "@opal/components";
import { SvgUser, SvgUsers } from "@opal/icons";

export type TransferOwnershipTarget =
  | {
      label: string;
      type: "group";
      value: `group-${number}`;
    }
  | {
      label: string;
      type: "user";
      value: `user-${string}`;
    }
  | null;

export interface TransferOwnershipViewProps {
  agent: {
    owner: MinimalUserSnapshot | null;
    owner_group?: PersonaOwnerGroup | null;
  } | null;
  groups: MinimalUserGroupSnapshot[];
  onSelectedTargetChange: (target: TransferOwnershipTarget) => void;
  selectedTarget: TransferOwnershipTarget;
  users: MinimalUserSnapshot[];
}

export function TransferOwnershipView({
  agent,
  groups,
  onSelectedTargetChange,
  selectedTarget,
  users,
}: TransferOwnershipViewProps) {
  const t = useTranslations("chat.modals.share");
  const [inputValue, setInputValue] = useState("");

  useEffect(() => {
    // Only sync the field when a real selection arrives. A null target comes
    // from the user typing to change the selection, where their input must stand.
    if (selectedTarget) {
      setInputValue(selectedTarget.value);
    }
  }, [selectedTarget]);

  const options = useMemo(() => {
    const ownerUserId = agent?.owner?.id;
    const ownerGroupId = agent?.owner_group?.id;
    const currentOwnerLabel = t("transferOwnership.currentOwner.label");

    const userOptions = users.map((user) => ({
      value: `user-${user.id}`,
      title: user.email,
      icon: SvgUser,
      description: ownerUserId === user.id ? currentOwnerLabel : undefined,
      disabled: ownerUserId === user.id,
    }));

    const groupOptions = groups.map((group) => ({
      value: `group-${group.id}`,
      title: group.name,
      icon: SvgUsers,
      description:
        ownerGroupId === group.id
          ? currentOwnerLabel
          : t("transferOwnership.groupTag.label"),
      disabled: ownerGroupId === group.id,
    }));

    return [...userOptions, ...groupOptions];
  }, [agent?.owner?.id, agent?.owner_group?.id, groups, t, users]);

  function handleValueChange(value: string) {
    const selectedOption = options.find((option) => option.value === value);
    if (!selectedOption) {
      onSelectedTargetChange(null);
      return;
    }

    if (value.startsWith("user-")) {
      onSelectedTargetChange({
        label: selectedOption.title,
        type: "user",
        value: value as `user-${string}`,
      });
      return;
    }

    onSelectedTargetChange({
      label: selectedOption.title,
      type: "group",
      value: value as `group-${number}`,
    });
  }

  return (
    <Section gap={1} height="auto" alignItems="stretch">
      <Text as="p" color="text-03" font="secondary-body">
        {t("transferOwnership.targetInput.label")}
      </Text>

      <InputSingleComboBox
        onChange={(event) => {
          setInputValue(event.target.value);
          onSelectedTargetChange(null);
        }}
        onValueChange={handleValueChange}
        options={options}
        placeholder={t("transferOwnership.targetInput.placeholder")}
        value={inputValue}
      />
    </Section>
  );
}
