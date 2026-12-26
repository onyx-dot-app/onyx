"use client";

import { useCallback, useState } from "react";
import { useTranslations } from "next-intl";
import {
  ConfirmationModalLayout,
  InputHorizontal,
  Section,
  toast,
} from "@opal/layouts";
import { SvgTrash } from "@opal/icons";
import {
  Button,
  CopyButton,
  InputImage,
  Text,
  useCreateModal,
} from "@opal/components";
import { useUser } from "@/providers/UserProvider";
import {
  buildUserProfileImageUrl,
  getUserAddressedName,
  getUserEmail,
} from "@/lib/users/svc";
import UserAvatar from "@/refresh-components/avatars/UserAvatar";
import { ProfileFields } from "@/lib/users/components";
import useChatSessions from "@/hooks/useChatSessions";
import { useUnseenRuns } from "@/lib/chat/runStatus";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { deleteAllChatSessions } from "@/app/app/services/lib";
import SettingsSection from "@/views/settings/SettingsSection";
import SignInMethodsSection from "@/views/settings/SignInMethodsSection";

// Loaded on first use: it bundles the cropper.
const PROFILE_PHOTO_SIZE_PX = 40;
const PROFILE_IMAGE_API = "/api/user/profile-image";

export default function AccountSettings() {
  const t = useTranslations("settings");
  const { user, isAdmin, refreshUser } = useUser();
  const { refreshChatSessions } = useChatSessions();
  const [isDeleting, setIsDeleting] = useState(false);
  const deleteAllChatsModal = useCreateModal();

  const profileImageUrl = buildUserProfileImageUrl(user);

  // `InputImage` shows busy until this settles.
  async function changeProfileImage(request: () => Promise<Response>) {
    try {
      const response = await request();
      if (!response.ok) {
        throw new Error(`Profile photo request failed: ${response.status}`);
      }
      await refreshUser();
    } catch (error) {
      console.error(error);
      toast.error(t("profile.photo.toasts.updateFailed"));
    }
  }

  const handleDeleteAllChats = useCallback(async () => {
    setIsDeleting(true);
    try {
      const response = await deleteAllChatSessions();
      if (response.ok) {
        useChatSessionStore.getState().suppressRunMarkers();
        useUnseenRuns.getState().clearAll();
        await refreshChatSessions();
        deleteAllChatsModal.toggle(false);
      } else {
        throw new Error("Failed to delete all chat sessions");
      }
    } catch (error) {
      toast.error(t("dangerZone.deleteAllChats.toasts.deleteFailed"));
    } finally {
      setIsDeleting(false);
    }
  }, [refreshChatSessions, deleteAllChatsModal.toggle, t]);

  return (
    <>
      <deleteAllChatsModal.Provider>
        <ConfirmationModalLayout
          icon={SvgTrash}
          title={t("dangerZone.deleteAllChats.confirm.title")}
          onClose={() => deleteAllChatsModal.toggle(false)}
          submit={
            <Button
              disabled={isDeleting}
              variant="danger"
              onClick={() => {
                void handleDeleteAllChats();
              }}
            >
              {isDeleting
                ? t("dangerZone.deleteAllChats.confirm.deleting")
                : t("dangerZone.deleteAllChats.confirm.submit")}
            </Button>
          }
        >
          <Section gap={2} alignItems="start">
            <Text as="p" font="main-ui-body" color="text-05">
              {t("dangerZone.deleteAllChats.confirm.description")}
            </Text>
            <Text as="p" font="main-ui-body" color="text-05">
              {t("dangerZone.deleteAllChats.confirm.question")}
            </Text>
          </Section>
        </ConfirmationModalLayout>
      </deleteAllChatsModal.Provider>

      <Section gap={8}>
        <SettingsSection title={t("profile.title")}>
          <InputHorizontal
            title={t("profile.photo.title")}
            description={t("profile.photo.description")}
            center
          >
            <InputImage
              src={profileImageUrl}
              size={PROFILE_PHOTO_SIZE_PX}
              aria-label={
                profileImageUrl
                  ? t("profile.photo.editButton.ariaLabel")
                  : t("profile.photo.uploadButton.ariaLabel")
              }
              placeholder={
                <UserAvatar
                  name={getUserAddressedName(user)}
                  email={getUserEmail(user)}
                  imageUrl={null}
                  size={PROFILE_PHOTO_SIZE_PX}
                />
              }
              onChange={(photo) => {
                const formData = new FormData();
                formData.append("file", photo);
                return changeProfileImage(() =>
                  fetch(PROFILE_IMAGE_API, { method: "POST", body: formData })
                );
              }}
              onRemove={() =>
                changeProfileImage(() =>
                  fetch(PROFILE_IMAGE_API, { method: "DELETE" })
                )
              }
            />
          </InputHorizontal>
          <ProfileFields />
        </SettingsSection>

        <SignInMethodsSection />

        <SettingsSection title={t("organization.title")}>
          <InputHorizontal
            title={t("organization.role.title")}
            description={t("organization.role.description")}
            center
          >
            <Text as="p" font="main-ui-body" color="text-04">
              {isAdmin
                ? t("organization.role.admin")
                : user?.is_group_manager
                  ? t("organization.role.groupManager")
                  : t("organization.role.basic")}
            </Text>
          </InputHorizontal>
          {user?.tenant_id && (
            <InputHorizontal
              title={t("organization.tenantId.title")}
              description={t("organization.tenantId.description")}
              center
            >
              <Section flexDirection="row" gap={0.5} width="fit">
                <Text as="p" font="main-ui-body" color="text-04">
                  {user.tenant_id}
                </Text>
                <CopyButton
                  getCopyText={() => user.tenant_id ?? ""}
                  tooltip={t("organization.tenantId.copyTooltip")}
                />
              </Section>
            </InputHorizontal>
          )}
        </SettingsSection>

        <SettingsSection title={t("dangerZone.title")}>
          <InputHorizontal
            title={t("dangerZone.deleteAllChats.title")}
            description={t("dangerZone.deleteAllChats.description")}
            center
          >
            <Button
              variant="danger"
              prominence="secondary"
              onClick={() => deleteAllChatsModal.toggle(true)}
              icon={SvgTrash}
              interaction={deleteAllChatsModal.isOpen ? "hover" : "rest"}
            >
              {t("dangerZone.deleteAllChats.button")}
            </Button>
          </InputHorizontal>
        </SettingsSection>
      </Section>
    </>
  );
}
