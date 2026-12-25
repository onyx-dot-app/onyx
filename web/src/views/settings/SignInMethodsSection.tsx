"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import type {
  SignInMethodKind,
  SignInMethodSnapshot,
} from "@onyx-ai/shared/api";
import { useNavigation } from "@opal/navigation";
import {
  ConfirmationModalLayout,
  Content,
  Section,
  toast,
} from "@opal/layouts";
import { SvgKey, SvgLock, SvgMail, SvgTrash, SvgUserKey } from "@opal/icons";
import {
  AttachmentItemButton,
  Badge,
  Button,
  Card,
  Text,
  useCreateModal,
} from "@opal/components";
import type { IconFunctionComponent } from "@opal/types";
import { loginPath } from "@/lib/auth/paths";
import { formatDateLog } from "@/lib/dateUtils";
import { FetchError } from "@/lib/fetcher";
import { useMySignInMethods } from "@/lib/sign-in-methods/hooks";
import { removeMySignInMethod } from "@/lib/sign-in-methods/svc";
import { clearSignedOutState } from "@/lib/users/svc";
import { useUser } from "@/providers/UserProvider";
import { SSO_PROVIDER_DETAILS } from "@/lib/sso/utils";
import ChangePasswordButton from "@/views/settings/ChangePasswordButton";

const METHOD_ICONS = {
  PASSWORD: SvgLock,
  SSO: SvgUserKey,
  EMAIL_LINK: SvgMail,
  JWT: SvgKey,
} satisfies Record<SignInMethodKind, IconFunctionComponent>;

interface MethodBadgeProps {
  method: SignInMethodSnapshot;
}

/**
 * What is not usual about a method. One badge at most: a method that the
 * user cannot use comes before a method that the user cannot remove.
 */
function MethodBadge({ method }: MethodBadgeProps) {
  const t = useTranslations("settings.signInMethods.badges");
  if (method.turned_off) {
    return (
      <Badge
        color="warning"
        title={t("turnedOff.title")}
        tooltip={t("turnedOff.tooltip")}
      />
    );
  }
  if (method.remove_blocked_by === "LAST_WAY_IN") {
    return (
      <Badge title={t("onlyMethod.title")} tooltip={t("onlyMethod.tooltip")} />
    );
  }
  return null;
}

/**
 * The ways that can sign in to the user's account, each with a control to
 * remove it. A password also has the control to change it.
 */
export default function SignInMethodsSection() {
  const t = useTranslations("settings.signInMethods");
  const navigation = useNavigation();
  const { user } = useUser();
  const { methods, isLoading, error } = useMySignInMethods();
  const removeModal = useCreateModal();
  const [toRemove, setToRemove] = useState<SignInMethodSnapshot | null>(null);
  const [isRemoving, setIsRemoving] = useState(false);

  function methodName(method: SignInMethodSnapshot): string {
    switch (method.kind) {
      case "PASSWORD":
        return t("kinds.password");
      case "EMAIL_LINK":
        return t("kinds.emailLink");
      case "JWT":
        return t("kinds.jwt");
      case "SSO":
        return (
          method.provider_display_name ?? method.provider_name ?? t("kinds.sso")
        );
    }
  }

  // An SSO method shows the logo of its provider type.
  function methodIcon(method: SignInMethodSnapshot): IconFunctionComponent {
    return method.provider_type
      ? SSO_PROVIDER_DETAILS[method.provider_type].icon
      : METHOD_ICONS[method.kind];
  }

  function removeBlockedTooltip(
    method: SignInMethodSnapshot
  ): string | undefined {
    switch (method.remove_blocked_by) {
      case "LAST_WAY_IN":
        return t("remove.blocked.lastWayIn");
      case "WORKSPACE_SETTING":
        return t("remove.blocked.workspaceSetting");
      default:
        return undefined;
    }
  }

  function openRemoveModal(method: SignInMethodSnapshot) {
    setToRemove(method);
    removeModal.toggle(true);
  }

  async function handleRemove(method: SignInMethodSnapshot) {
    setIsRemoving(true);
    try {
      await removeMySignInMethod(method.id);
      // The server ended this session with the others.
      await clearSignedOutState();
      navigation.load(loginPath({ autoRedirectToSso: false }));
    } catch (removeError) {
      toast.error(
        removeError instanceof FetchError
          ? removeError.message
          : t("remove.toasts.failed")
      );
      setIsRemoving(false);
    }
  }

  return (
    <>
      <removeModal.Provider>
        {toRemove && (
          <ConfirmationModalLayout
            icon={SvgTrash}
            title={t("remove.confirm.title")}
            onClose={() => removeModal.toggle(false)}
            submit={
              <Button
                disabled={isRemoving}
                variant="danger"
                onClick={() => {
                  void handleRemove(toRemove);
                }}
              >
                {isRemoving
                  ? t("remove.confirm.submitting")
                  : t("remove.confirm.submit")}
              </Button>
            }
          >
            <Section gap={2} alignItems="start">
              <Text as="p" font="main-ui-body" color="text-05">
                {t("remove.confirm.description", {
                  name: methodName(toRemove),
                })}
              </Text>
              <Text as="p" font="main-ui-body" color="text-05">
                {t("remove.confirm.consequence")}
              </Text>
              {toRemove.kind === "SSO" && (
                <Text as="p" font="main-ui-body" color="text-03">
                  {t("remove.confirm.ssoNote", { name: methodName(toRemove) })}
                </Text>
              )}
            </Section>
          </ConfirmationModalLayout>
        )}
      </removeModal.Provider>

      <Section gap={3}>
        <Content
          font="main-content-emphasis"
          title={t("title")}
          description={t("description")}
          width="full"
        />
        <Card border="solid" padding={1} rounding={4}>
          {methods.length === 0 ? (
            <Section flexDirection="row" justifyContent="between" padding={3}>
              <Text as="p" font="secondary-body" color="text-03">
                {isLoading
                  ? t("loading")
                  : error
                    ? t("loadFailed")
                    : t("empty")}
              </Text>
              {/* The password stays changeable when the list does not load. */}
              {error && user?.password_configured ? (
                <ChangePasswordButton />
              ) : null}
            </Section>
          ) : (
            <Section gap={1}>
              {methods.map((method) => (
                <AttachmentItemButton
                  key={method.id}
                  prominence="secondary"
                  icon={methodIcon(method)}
                  title={methodName(method)}
                  description={t("row.added", {
                    added: formatDateLog(method.created_at),
                  })}
                  gap={4}
                  centerChildren={
                    // The dates have one length, so the badges of all rows
                    // start at one place.
                    <Section flexDirection="row" justifyContent="start" gap={2}>
                      <Section width="fit">
                        <Text
                          as="p"
                          font="secondary-body"
                          color="text-03"
                          maxLines={1}
                        >
                          {t("row.lastUsed", {
                            lastUsed: formatDateLog(method.last_used_at),
                          })}
                        </Text>
                      </Section>
                      <MethodBadge method={method} />
                    </Section>
                  }
                  rightChildren={
                    // The default button size is as tall as the action slot,
                    // so each button fills it and the row's padding is the
                    // space around the button.
                    <Section flexDirection="row" gap={0} width="fit">
                      {method.kind === "PASSWORD" && <ChangePasswordButton />}
                      <Button
                        icon={SvgTrash}
                        prominence="tertiary"
                        disabled={method.remove_blocked_by != null}
                        tooltip={removeBlockedTooltip(method)}
                        tooltipSide="end"
                        interaction={
                          removeModal.isOpen && toRemove?.id === method.id
                            ? "hover"
                            : "rest"
                        }
                        aria-label={t("remove.ariaLabel", {
                          name: methodName(method),
                        })}
                        onClick={() => openRemoveModal(method)}
                      />
                    </Section>
                  }
                />
              ))}
            </Section>
          )}
        </Card>
      </Section>
    </>
  );
}
