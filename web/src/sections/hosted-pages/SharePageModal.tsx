"use client";

import { useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import type {
  HostedPageRole,
  HostedPageShareRequest,
  HostedPageShares,
} from "@onyx-ai/shared/api";
import {
  Button,
  CopyButton,
  Dropdown,
  IconContainer,
  InputTypeIn,
  Modal,
  Text,
  useModal,
  type DropdownItem,
} from "@opal/components";
import { useFocusOnMount } from "@opal/hooks";
import { SvgUser, SvgUsers, SvgX } from "@opal/icons";
import { InputPadder, Section, toast } from "@opal/layouts";
import { useOpalStrings } from "@opal/strings";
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
} from "@/lib/hostedPages/svc";
import {
  SharePermissionMenu,
  type SharePermissionMenuOption,
} from "@/lib/permissions/components";
import { SWR_KEYS } from "@/lib/swr-keys";
import { getUserInitials } from "@/lib/users/svc";
import { useUser } from "@/providers/UserProvider";

type ShareRole = HostedPageShareRequest["role"];
type EditedPageShare = HostedPageShare & { role: ShareRole };

const NEW_SHARE_ROLE: ShareRole = "VIEWER";
const SHARE_ROLES = [
  "VIEWER",
  "COMMENTER",
  "EDITOR",
] as const satisfies readonly ShareRole[];
const ROLE_DESCRIPTION_KEYS = {
  VIEWER: "shareModal.roleOption.viewer.description",
  COMMENTER: "shareModal.roleOption.commenter.description",
  EDITOR: "shareModal.roleOption.editor.description",
} as const satisfies Record<ShareRole, string>;

interface PersonRowProps {
  /** Left out for a user group, which shows the group icon. */
  email?: string;
  name: string;
  children: React.ReactNode;
}

function PersonRow({ email, name, children }: PersonRowProps) {
  return (
    <Section
      role="listitem"
      flexDirection="row"
      alignItems="center"
      gap={3}
      padding={[1, 2]}
      height="auto"
    >
      {email === undefined ? (
        <IconContainer size="main-content" avatar="icon" icon={SvgUsers} />
      ) : (
        <IconContainer
          size="main-content"
          avatar="user"
          initials={getUserInitials(null, email)}
        />
      )}
      <Section grow={1} alignItems="start" height="auto">
        <Text as="p" maxLines={1} overflowTooltip>
          {name}
        </Text>
      </Section>
      {children}
    </Section>
  );
}

interface SharePageModalProps {
  artifactId: string;
  /** The page's name, for the header. */
  name: string;
  ownerEmail: string;
  /** Called after each change of a share that the server took. */
  onSaved?: () => void;
}

/** The share dialog of the user's own hosted page. Each change applies at
 * once. Mount it in a `useCreateModal` `Provider`, outside the page's SWR
 * cache. */
export default function SharePageModal({
  artifactId,
  name,
  ownerEmail,
  onSaved,
}: SharePageModalProps) {
  const t = useTranslations("chat.hostedPage");
  const tShare = useTranslations("chat.modals.share");
  const strings = useOpalStrings();
  const roleLabel = useHostedPageRoleLabel();
  const modal = useModal();
  const focusOnMount = useFocusOnMount<HTMLInputElement>();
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
  const pickerErrorDetail = fetchErrorDetail(pickerError);
  const [query, setQuery] = useState("");
  const [pickerOpen, setPickerOpen] = useState(false);
  // The changes on their way to the server, by share key. Null is a removal.
  const [saving, setSaving] = useState<
    ReadonlyMap<string, EditedPageShare | null>
  >(new Map());

  const saved: HostedPageShare[] = shares
    ? [...shares.users, ...shares.groups]
    : [];
  const savedKeys = new Set(saved.map(hostedPageShareKey));
  const shown: HostedPageShare[] = [
    ...saved.flatMap((share) => {
      const change = saving.get(hostedPageShareKey(share));
      return change === undefined ? [share] : change === null ? [] : [change];
    }),
    ...[...saving].flatMap(([key, change]) =>
      change === null || savedKeys.has(key) ? [] : [change]
    ),
  ];
  const shownKeys = new Set(shown.map(hostedPageShareKey));

  async function apply(share: HostedPageShare, change: EditedPageShare | null) {
    const key = hostedPageShareKey(share);
    setSaving((current) => new Map(current).set(key, change));
    try {
      if (change) await setHostedPageShare(artifactId, change, change.role);
      else await removeHostedPageShare(artifactId, share);
      onSaved?.();
    } catch (reason) {
      toast.error(fetchErrorDetail(reason) ?? t("shareModal.saveError"), {
        description: t("shareModal.saveFailedFor", {
          names: hostedPageShareName(share),
        }),
      });
    }
    // The row shows its change until the list has what the server has now.
    await mutate();
    setSaving(
      (current) => new Map([...current].filter(([other]) => other !== key))
    );
  }

  function add(share: EditedPageShare) {
    setQuery("");
    setPickerOpen(false);
    void apply(share, share);
  }

  const offersGroups = (groups ?? []).length > 0;
  const placeholder = t("shareModal.addPeople.placeholder", {
    groups: offersGroups ? "yes" : "no",
  });
  const candidates: EditedPageShare[] = [
    ...(users ?? [])
      .filter((user) => user.id !== currentUser?.id)
      .map((user) => ({
        user_id: user.id,
        email: user.email,
        role: NEW_SHARE_ROLE,
      })),
    ...(groups ?? []).map((group) => ({
      group_id: group.id,
      name: group.name,
      role: NEW_SHARE_ROLE,
    })),
  ];
  const needle = query.trim().toLowerCase();
  const offered = new Map(
    candidates
      .filter((share) => !shownKeys.has(hostedPageShareKey(share)))
      // The list also matches an option's value, which holds an id.
      .filter((share) =>
        hostedPageShareName(share).toLowerCase().includes(needle)
      )
      .map((share) => [hostedPageShareKey(share), share])
  );
  const pickerItems: DropdownItem[] = [...offered].map(([key, share]) =>
    "user_id" in share
      ? { kind: "option", value: key, title: share.email, icon: SvgUser }
      : {
          kind: "option",
          value: key,
          title: share.name,
          description: tShare("addPeople.groupSuggestion.description"),
          icon: SvgUsers,
        }
  );

  const roleOptions = SHARE_ROLES.map(
    (role): SharePermissionMenuOption<HostedPageRole> => ({
      value: role,
      label: roleLabel(role),
      description: t(ROLE_DESCRIPTION_KEYS[role]),
    })
  );

  return (
    <Modal open={modal.isOpen} onOpenChange={modal.toggle}>
      <Modal.Content
        width="sm"
        maxHeight="80dvh"
        // No change waits in the dialog, so one Escape closes it.
        preventAccidentalClose={false}
      >
        <Dialog.Title className="sr-only">
          {t("shareModal.title", { name })}
        </Dialog.Title>
        <Section
          flexDirection="row"
          alignItems="center"
          gap={1}
          padding={[3, 3, 1, 4]}
          height="auto"
        >
          <Section grow={1} alignItems="start" height="auto">
            <Text as="p" font="main-content-body" maxLines={1} overflowTooltip>
              {name}
            </Text>
          </Section>
          <CopyButton
            size="md"
            getCopyText={() =>
              `${window.location.origin}${hostedPagePath(artifactId)}`
            }
          >
            {t("copyLinkItem.title")}
          </CopyButton>
          <Button
            aria-label={strings.close}
            tooltip={strings.close}
            icon={SvgX}
            prominence="tertiary"
            size="md"
            onClick={() => modal.toggle(false)}
          />
        </Section>
        <Modal.Body twoTone={false} padding={2} gap={2} alignItems="stretch">
          {!shares ? (
            <Section height="auto" padding={6}>
              <Text as="p" color="text-03" font="secondary-body">
                {error
                  ? (fetchErrorDetail(error) ?? t("shareModal.loadError"))
                  : t("shareModal.loading")}
              </Text>
            </Section>
          ) : (
            <>
              <InputPadder>
                <Dropdown open={pickerOpen} onOpenChange={setPickerOpen}>
                  <Dropdown.Trigger asChild typeIn>
                    <InputTypeIn
                      ref={focusOnMount}
                      icon="search"
                      aria-label={placeholder}
                      placeholder={placeholder}
                      value={query}
                      onChange={(event) => {
                        setQuery(event.target.value);
                        setPickerOpen(true);
                      }}
                    />
                  </Dropdown.Trigger>
                  <Dropdown.Data
                    label={placeholder}
                    items={pickerItems}
                    query={needle}
                    value=""
                    onSelect={(option) => {
                      const share = offered.get(option.value);
                      if (share) add(share);
                    }}
                  />
                </Dropdown>
              </InputPadder>
              {!!pickerError && (
                <Section
                  role="alert"
                  alignItems="start"
                  gap={0}
                  padding={[0, 2]}
                  height="auto"
                >
                  <Text as="p" color="text-03" font="secondary-body">
                    {t("shareModal.addPeople.loadError")}
                  </Text>
                  {!!pickerErrorDetail && (
                    <Text as="p" color="text-03" font="secondary-body">
                      {pickerErrorDetail}
                    </Text>
                  )}
                </Section>
              )}
              <Section
                role="list"
                aria-label={t("shareModal.people.label")}
                gap={1}
                padding={[0, 0, 2, 0]}
                height="auto"
                alignItems="stretch"
              >
                <PersonRow
                  email={ownerEmail}
                  name={t("shareModal.ownerRow.title", { email: ownerEmail })}
                >
                  <Section width="auto" height="auto" padding={[0, 2]}>
                    <Text color="text-03">{roleLabel("OWNER")}</Text>
                  </Section>
                </PersonRow>
                {shown.map((share) => {
                  const key = hostedPageShareKey(share);
                  const sharedWith = hostedPageShareName(share);
                  return (
                    <PersonRow
                      key={key}
                      email={"user_id" in share ? share.email : undefined}
                      name={sharedWith}
                    >
                      <SharePermissionMenu
                        ariaLabel={t("shareModal.accessMenu.label", {
                          name: sharedWith,
                        })}
                        value={share.role}
                        options={roleOptions}
                        disabled={saving.has(key)}
                        onChange={(role) => {
                          // The menu offers no OWNER. The check narrows the type.
                          if (role === "OWNER" || role === share.role) return;
                          void apply(share, { ...share, role });
                        }}
                        onRemove={() => void apply(share, null)}
                        menuWidth={60}
                        menuAlign="end"
                      />
                    </PersonRow>
                  );
                })}
              </Section>
            </>
          )}
        </Modal.Body>
      </Modal.Content>
    </Modal>
  );
}
