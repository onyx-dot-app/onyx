"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import { SvgBlocks, SvgOrganization, SvgUsers } from "@opal/icons";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import type { CustomSkill } from "@/lib/skills/types";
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
import BulkSharingModal from "@/sections/modals/BulkSharingModal";
import {
  ShareLevelField,
  ShareScopeCards,
} from "@/sections/modals/ShareAccessTable";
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
  onSave: (sharing: PluginShareUpdatePayload) => Promise<boolean>;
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

  return (
    <BulkSharingModal
      icon={SvgBlocks}
      title={nounCopy("shareTitle", { count })}
      description={nounCopy("shareDescription")}
      open={open}
      saving={saving}
      onClose={onClose}
      groupPermission={Permission.MANAGE_PLUGINS}
      notice={!sharingAllowed && <SharingOffNotice />}
      pickerDisabled={!sharingAllowed}
      addAccessDescription={nounCopy("addAccessDescription")}
      settingsChanged={scope !== "KEEP" || policy !== KEEP}
      applyLabel={nounCopy("apply", { count })}
      applyDisabled={hiddenCount === null || (scope === "PUBLIC" && publishOff)}
      onReset={() => {
        setScope("KEEP");
        setPolicy(KEEP);
      }}
      onSave={({ userShares, groupShares }) => {
        const sharing: PluginShareUpdatePayload = {};
        if (scope === "PUBLIC") sharing.public_permission = "VIEWER";
        if (policy !== KEEP)
          sharing.installation_policy = fromPolicyChoice(policy);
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
        return onSave(sharing);
      }}
    >
      <ShareScopeCards
        label={shareCopy("accessTitle")}
        value={scope}
        disabled={saving}
        onChange={canChangeOrgAccess ? setScope : undefined}
        options={[
          {
            value: "KEEP",
            title: bulkCopy("unchanged"),
            description: bulkCopy("keepDescription"),
            icon: SvgUsers,
          },
          {
            value: "PUBLIC",
            title: bulkCopy("everyone"),
            description: bulkCopy("everyoneDescription"),
            icon: SvgOrganization,
          },
        ]}
      />
      {isOrganizationManager && (
        <ShareLevelField
          title={shareCopy("installation.title")}
          value={policy}
          defaultOption={KEEP}
          disabled={saving}
          options={[
            { value: KEEP, title: bulkCopy("unchanged") },
            ...companyOptions,
          ]}
          onChange={(value) => {
            if (value === KEEP || isPolicyChoice(value)) setPolicy(value);
          }}
        />
      )}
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
    </BulkSharingModal>
  );
}
