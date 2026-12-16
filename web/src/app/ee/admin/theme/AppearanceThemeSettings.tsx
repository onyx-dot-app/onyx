"use client";

import { prefersReducedMotion } from "@opal/utils";
import { useTranslations } from "next-intl";
import { FormField } from "@/refresh-components/form/FormField";
import {
  Button,
  Divider,
  InputTextArea,
  InputTypeIn,
  InputSwitch,
  Tabs,
  Badge,
  Popover,
} from "@opal/components";
import Preview from "@/app/ee/admin/theme/Preview";
import CharacterCount from "@/refresh-components/CharacterCount";
import { InputImage } from "@opal/components";
import { Disabled } from "@opal/core";
import { useFormikContext } from "formik";
import { useTheme } from "next-themes";
import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from "react";
import type { PreviewHighlightTarget } from "./Preview";
import { SvgEdit, SvgMoon, SvgSun } from "@opal/icons";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { PlanTag } from "@/lib/tiers/components";
import { Section } from "@opal/layouts";
import { ThemeColorsStyle } from "@/lib/settings/components";
import {
  DEFAULT_CONTRAST,
  MAX_CONTRAST,
  MIN_CONTRAST,
  isHexColor,
  themeColorsOf,
} from "@/lib/settings/themeColors";
import { PaneSlider } from "@/sections/model-selector/setting-controls";
import { HexColorPicker } from "react-colorful";
import type { IconProps } from "@opal/types";

interface AppearanceThemeSettingsProps {
  selectedLogo: File | null;
  setSelectedLogo: (file: File | null) => void;
  logoVersion: number;
  charLimits: {
    application_name: number;
    custom_greeting_message: number;
    custom_login_subtitle: number;
    custom_header_content: number;
    custom_lower_disclaimer_content: number;
    custom_popup_header: number;
    custom_popup_content: number;
    consent_screen_prompt: number;
    system_announcement_header: number;
    system_announcement_content: number;
  };
}

export interface AppearanceThemeSettingsRef {
  focusFirstError: (errors: Record<string, any>) => void;
}

export const AppearanceThemeSettings = forwardRef<
  AppearanceThemeSettingsRef,
  AppearanceThemeSettingsProps
>(function AppearanceThemeSettings(
  { selectedLogo, setSelectedLogo, logoVersion, charLimits },
  ref
) {
  const t = useTranslations("admin.theme");
  const tAuth = useTranslations("auth");
  const { values, errors, setFieldValue } = useFormikContext<any>();
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const applicationNameInputRef = useRef<HTMLInputElement>(null);
  const greetingMessageInputRef = useRef<HTMLInputElement>(null);
  const loginSubtitleInputRef = useRef<HTMLInputElement>(null);
  const headerContentInputRef = useRef<HTMLInputElement>(null);
  const lowerDisclaimerInputRef = useRef<HTMLTextAreaElement>(null);
  const noticeHeaderInputRef = useRef<HTMLInputElement>(null);
  const noticeContentInputRef = useRef<HTMLTextAreaElement>(null);
  const consentPromptTextAreaRef = useRef<HTMLTextAreaElement>(null);
  const customHelpLinkUrlInputRef = useRef<HTMLInputElement>(null);
  const baseColorInputRef = useRef<HTMLInputElement>(null);
  const accentColorInputRef = useRef<HTMLInputElement>(null);
  const systemAnnouncementHeaderInputRef = useRef<HTMLInputElement>(null);
  const systemAnnouncementContentInputRef = useRef<HTMLTextAreaElement>(null);
  const prevShowFirstVisitNoticeRef = useRef<boolean>(
    Boolean(values.show_first_visit_notice)
  );
  const prevEnableConsentScreenRef = useRef<boolean>(
    Boolean(values.enable_consent_screen)
  );
  const prevSystemAnnouncementEnabledRef = useRef<boolean>(
    Boolean(values.system_announcement_enabled)
  );
  const [focusedPreviewTarget, setFocusedPreviewTarget] =
    useState<PreviewHighlightTarget | null>(null);
  const [hoveredPreviewTarget, setHoveredPreviewTarget] =
    useState<PreviewHighlightTarget | null>(null);

  const highlightTarget = useMemo(
    () => focusedPreviewTarget ?? hoveredPreviewTarget,
    [focusedPreviewTarget, hoveredPreviewTarget]
  );

  const getPreviewHandlers = (target: PreviewHighlightTarget) => ({
    onFocus: () => setFocusedPreviewTarget(target),
    onBlur: () =>
      setFocusedPreviewTarget((cur) => (cur === target ? null : cur)),
    onMouseEnter: () => setHoveredPreviewTarget(target),
    onMouseLeave: () =>
      setHoveredPreviewTarget((cur) => (cur === target ? null : cur)),
  });

  // Expose focusFirstError method to parent component
  useImperativeHandle(ref, () => ({
    focusFirstError: (errors: Record<string, any>) => {
      // Focus on the first field with an error, in priority order
      const fieldRefs = [
        { name: "application_name", ref: applicationNameInputRef },
        { name: "theme_base_color", ref: baseColorInputRef },
        { name: "theme_accent_color", ref: accentColorInputRef },
        { name: "custom_greeting_message", ref: greetingMessageInputRef },
        { name: "custom_header_content", ref: headerContentInputRef },
        {
          name: "custom_lower_disclaimer_content",
          ref: lowerDisclaimerInputRef,
        },
        { name: "custom_login_subtitle", ref: loginSubtitleInputRef },
        { name: "custom_popup_header", ref: noticeHeaderInputRef },
        { name: "custom_popup_content", ref: noticeContentInputRef },
        { name: "consent_screen_prompt", ref: consentPromptTextAreaRef },
        { name: "custom_help_link_url", ref: customHelpLinkUrlInputRef },
        {
          name: "system_announcement_header",
          ref: systemAnnouncementHeaderInputRef,
        },
        {
          name: "system_announcement_content",
          ref: systemAnnouncementContentInputRef,
        },
      ];
      for (const field of fieldRefs) {
        if (errors[field.name] && field.ref.current) {
          field.ref.current.focus();
          field.ref.current.scrollIntoView({
            behavior: prefersReducedMotion() ? "auto" : "smooth",
            block: "center",
          });
          break;
        }
      }
    },
  }));

  useEffect(() => {
    const prev = prevShowFirstVisitNoticeRef.current;
    const next = Boolean(values.show_first_visit_notice);

    if (!prev && next) {
      requestAnimationFrame(() => {
        noticeHeaderInputRef.current?.focus();
      });
    }

    prevShowFirstVisitNoticeRef.current = next;
  }, [values.show_first_visit_notice]);

  useEffect(() => {
    const prev = prevEnableConsentScreenRef.current;
    const next = Boolean(values.enable_consent_screen);

    if (!prev && next) {
      requestAnimationFrame(() => {
        consentPromptTextAreaRef.current?.focus();
      });
    }

    prevEnableConsentScreenRef.current = next;
  }, [values.enable_consent_screen]);

  useEffect(() => {
    const prev = prevSystemAnnouncementEnabledRef.current;
    const next = Boolean(values.system_announcement_enabled);

    if (!prev && next) {
      requestAnimationFrame(() => {
        systemAnnouncementHeaderInputRef.current?.focus();
      });
    }

    prevSystemAnnouncementEnabledRef.current = next;
  }, [values.system_announcement_enabled]);

  const handleLogoEdit = () => {
    fileInputRef.current?.click();
  };

  const handleFileChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (file) {
      setSelectedLogo(file);
      setFieldValue("use_custom_logo", true);
    }
  };

  const handleLogoRemove = async () => {
    setFieldValue("use_custom_logo", false);
    setSelectedLogo(null);
  };

  // Memoize the blob URL to prevent creating new URLs on every render
  const logoObjectUrl = useMemo(() => {
    if (selectedLogo) {
      return URL.createObjectURL(selectedLogo);
    }
    return null;
  }, [selectedLogo]);

  useEffect(() => {
    return () => {
      if (logoObjectUrl) {
        URL.revokeObjectURL(logoObjectUrl);
      }
    };
  }, [logoObjectUrl]);

  const logoSrc = useMemo(() => {
    if (logoObjectUrl) {
      return logoObjectUrl;
    }
    if (values.use_custom_logo) {
      return `/api/enterprise-settings/logo?v=${logoVersion}`;
    }
    return undefined;
  }, [logoObjectUrl, values.use_custom_logo, logoVersion]);

  const hasLogo = Boolean(selectedLogo || values.use_custom_logo);
  const hasApplicationName = Boolean(values.application_name?.trim());

  useEffect(() => {
    if (values.logo_display_style === "logo_only" && !hasLogo) {
      setFieldValue("logo_display_style", "logo_and_name");
    } else if (
      values.logo_display_style === "name_only" &&
      !hasApplicationName
    ) {
      setFieldValue("logo_display_style", "logo_and_name");
    }
  }, [hasLogo, hasApplicationName, values.logo_display_style, setFieldValue]);

  return (
    <div className="flex flex-col gap-4 w-full">
      <input
        type="file"
        ref={fileInputRef}
        onChange={handleFileChange}
        accept="image/png,image/jpeg,image/jpg"
        style={{ display: "none" }}
      />

      <div className="flex gap-10 items-center">
        <div className="flex flex-col gap-4 w-full">
          <FormField state={errors.application_name ? "error" : "idle"}>
            <FormField.Label
              rightAction={
                <CharacterCount
                  value={values.application_name}
                  limit={charLimits.application_name}
                />
              }
            >
              {t("appName.label")}
            </FormField.Label>
            <FormField.Control asChild>
              <InputTypeIn
                ref={applicationNameInputRef}
                data-label="application-name-input"
                clearButton
                variant={errors.application_name ? "error" : undefined}
                value={values.application_name}
                {...getPreviewHandlers("sidebar")}
                onChange={(e) =>
                  setFieldValue("application_name", e.target.value)
                }
              />
            </FormField.Control>
            <FormField.Description>
              {t("appName.description")}
            </FormField.Description>
            <FormField.Message
              messages={{ error: errors.application_name as string }}
            />
          </FormField>

          <FormField state="idle">
            <FormField.Label>{t("logoStyle.label")}</FormField.Label>
            <FormField.Control>
              <Tabs
                value={values.logo_display_style}
                onValueChange={(value) =>
                  setFieldValue("logo_display_style", value)
                }
              >
                <Tabs.List>
                  <Tabs.Trigger
                    value="logo_and_name"
                    tooltip={t("logoStyle.both.tooltip")}
                    tooltipSide="top"
                    {...getPreviewHandlers("sidebar")}
                  >
                    {t("logoStyle.both.label")}
                  </Tabs.Trigger>
                  <Tabs.Trigger
                    value="logo_only"
                    disabled={!hasLogo}
                    tooltip={
                      hasLogo
                        ? t("logoStyle.logoOnly.tooltip")
                        : t("logoStyle.logoOnly.disabledTooltip")
                    }
                    tooltipSide="top"
                    {...getPreviewHandlers("sidebar")}
                  >
                    {t("logoStyle.logoOnly.label")}
                  </Tabs.Trigger>
                  <Tabs.Trigger
                    value="name_only"
                    disabled={!hasApplicationName}
                    tooltip={
                      hasApplicationName
                        ? t("logoStyle.nameOnly.tooltip")
                        : t("logoStyle.nameOnly.disabledTooltip")
                    }
                    tooltipSide="top"
                    {...getPreviewHandlers("sidebar")}
                  >
                    {t("logoStyle.nameOnly.label")}
                  </Tabs.Trigger>
                </Tabs.List>
              </Tabs>
            </FormField.Control>
            <FormField.Description>
              {t("logoStyle.description")}
            </FormField.Description>
          </FormField>
        </div>

        <FormField state="idle">
          <FormField.Label>{t("logo.label")}</FormField.Label>
          <FormField.Control>
            <InputImage
              src={logoSrc}
              onEdit={handleLogoEdit}
              onDrop={(file) => {
                setSelectedLogo(file);
                setFieldValue("use_custom_logo", true);
              }}
              onRemove={handleLogoRemove}
              showEditOverlay={false}
            />
          </FormField.Control>
          <div className="mt-2 w-full justify-center items-center flex">
            <Button
              disabled={!hasLogo}
              prominence="secondary"
              onClick={handleLogoEdit}
              icon={SvgEdit}
            >
              {t("logo.updateButton.label")}
            </Button>
          </div>
        </FormField>
      </div>

      <LiveThemePreview />
      <Disabled
        disabled={!enterpriseTier}
        tooltip={t("colors.enterpriseTooltip")}
      >
        <Section alignItems="stretch" gap={1}>
          <Section flexDirection="row" alignItems="start" gap={2}>
            <ThemeColorField
              name="theme_base_color"
              label={t("colors.base.label")}
              description={t("colors.base.description")}
              placeholder="#ffffff"
              inputRef={baseColorInputRef}
              enterpriseTier={enterpriseTier}
            />
            <ThemeColorField
              name="theme_accent_color"
              label={t("colors.accent.label")}
              description={t("colors.accent.description")}
              placeholder="#1c1c1c"
              inputRef={accentColorInputRef}
              enterpriseTier={enterpriseTier}
            />
          </Section>
          <Section flexDirection="row" alignItems="start" gap={2}>
            <ThemeContrastField enterpriseTier={enterpriseTier} />
            <ThemeModePreviewField />
          </Section>
        </Section>
      </Disabled>

      <Divider />

      <Preview
        className="mb-8"
        logoDisplayStyle={values.logo_display_style}
        applicationDisplayName={values.application_name ?? ""}
        chat_footer_content={
          values.custom_lower_disclaimer_content ||
          t("preview.chatFooter.placeholder")
        }
        chat_header_content={
          values.custom_header_content || t("preview.chatHeader.placeholder")
        }
        greeting_message={
          values.custom_greeting_message || t("preview.greeting.placeholder")
        }
        logoSrc={logoSrc}
        highlightTarget={highlightTarget}
      />

      <FormField state={errors.custom_greeting_message ? "error" : "idle"}>
        <FormField.Label
          rightAction={
            <CharacterCount
              value={values.custom_greeting_message}
              limit={charLimits.custom_greeting_message}
            />
          }
        >
          {t("greeting.label")}
        </FormField.Label>
        <FormField.Control asChild>
          <InputTypeIn
            ref={greetingMessageInputRef}
            data-label="greeting-message-input"
            clearButton
            variant={errors.custom_greeting_message ? "error" : undefined}
            value={values.custom_greeting_message}
            {...getPreviewHandlers("greeting")}
            onChange={(e) =>
              setFieldValue("custom_greeting_message", e.target.value)
            }
          />
        </FormField.Control>
        <FormField.Description>
          {t("greeting.description")}
        </FormField.Description>
        <FormField.Message
          messages={{ error: errors.custom_greeting_message as string }}
        />
      </FormField>

      <FormField state={errors.custom_header_content ? "error" : "idle"}>
        <FormField.Label
          rightAction={
            <CharacterCount
              value={values.custom_header_content}
              limit={charLimits.custom_header_content}
            />
          }
        >
          {t("chatHeader.label")}
        </FormField.Label>
        <FormField.Control asChild>
          <InputTypeIn
            ref={headerContentInputRef}
            data-label="chat-header-input"
            clearButton
            variant={errors.custom_header_content ? "error" : undefined}
            value={values.custom_header_content}
            {...getPreviewHandlers("chat_header")}
            onChange={(e) =>
              setFieldValue("custom_header_content", e.target.value)
            }
          />
        </FormField.Control>
        <FormField.Message
          messages={{ error: errors.custom_header_content as string }}
        />
      </FormField>

      <FormField
        state={errors.custom_lower_disclaimer_content ? "error" : "idle"}
      >
        <FormField.Label
          rightAction={
            <CharacterCount
              value={values.custom_lower_disclaimer_content}
              limit={charLimits.custom_lower_disclaimer_content}
            />
          }
        >
          {t("chatFooter.label")}
        </FormField.Label>
        <FormField.Control asChild>
          <InputTextArea
            ref={lowerDisclaimerInputRef}
            data-label="chat-footer-textarea"
            rows={3}
            placeholder={t("markdownContent.placeholder")}
            variant={
              errors.custom_lower_disclaimer_content ? "error" : undefined
            }
            value={values.custom_lower_disclaimer_content}
            {...getPreviewHandlers("chat_footer")}
            onChange={(e) =>
              setFieldValue("custom_lower_disclaimer_content", e.target.value)
            }
          />
        </FormField.Control>
        <FormField.Description>
          {t("chatFooter.description")}
        </FormField.Description>
        <FormField.Message
          messages={{ error: errors.custom_lower_disclaimer_content as string }}
        />
      </FormField>

      <FormField state={errors.custom_login_subtitle ? "error" : "idle"}>
        <FormField.Label
          rightAction={
            <CharacterCount
              value={values.custom_login_subtitle}
              limit={charLimits.custom_login_subtitle}
            />
          }
        >
          {t("loginSubtitle.label")}
        </FormField.Label>
        <FormField.Control asChild>
          <InputTypeIn
            ref={loginSubtitleInputRef}
            data-label="login-subtitle-input"
            clearButton
            placeholder={tAuth("login.welcomeSubtitle.text")}
            variant={errors.custom_login_subtitle ? "error" : undefined}
            value={values.custom_login_subtitle}
            onChange={(e) =>
              setFieldValue("custom_login_subtitle", e.target.value)
            }
          />
        </FormField.Control>
        <FormField.Description>
          {t("loginSubtitle.description")}
        </FormField.Description>
        <FormField.Message
          messages={{ error: errors.custom_login_subtitle as string }}
        />
      </FormField>

      <Disabled
        disabled={!enterpriseTier}
        tooltip={t("helpLink.enterpriseTooltip")}
      >
        <div className="flex gap-2 items-start">
          <FormField
            state={errors.custom_help_link_url ? "error" : "idle"}
            className="flex-1"
          >
            <FormField.Label>
              {t("helpLink.label")}
              {!enterpriseTier && <PlanTag plan={Tier.ENTERPRISE} />}
            </FormField.Label>
            <FormField.Control asChild>
              <InputTypeIn
                ref={customHelpLinkUrlInputRef}
                data-label="custom-help-link-url-input"
                clearButton
                placeholder={t("placeholders.helpUrl")}
                variant={
                  !enterpriseTier
                    ? "disabled"
                    : errors.custom_help_link_url
                      ? "error"
                      : undefined
                }
                value={values.custom_help_link_url}
                onChange={(e) =>
                  setFieldValue("custom_help_link_url", e.target.value)
                }
              />
            </FormField.Control>
            <FormField.Description>
              {t("helpLink.description")}
            </FormField.Description>
            <FormField.Message
              messages={{ error: errors.custom_help_link_url as string }}
            />
          </FormField>
          <FormField state="idle" className="flex-1">
            <FormField.Label className="invisible" aria-hidden="true">
              {t("helpLinkLabel.label")}
            </FormField.Label>
            <FormField.Control asChild>
              <InputTypeIn
                aria-label={t("helpLinkLabel.label")}
                data-label="custom-help-link-label-input"
                clearButton
                placeholder={t("helpLinkLabel.placeholder")}
                variant={!enterpriseTier ? "disabled" : undefined}
                value={values.custom_help_link_label}
                onChange={(e) =>
                  setFieldValue("custom_help_link_label", e.target.value)
                }
              />
            </FormField.Control>
          </FormField>
        </div>
      </Disabled>

      <Divider />

      <div className="flex flex-col gap-4 p-4 bg-background-tint-00 rounded-16">
        <FormField state="idle" className="gap-0">
          <div className="flex justify-between items-center">
            <FormField.Label>{t("firstVisit.label")}</FormField.Label>
            <FormField.Control>
              <InputSwitch
                aria-label={t("firstVisit.label")}
                data-label="first-visit-notice-toggle"
                checked={values.show_first_visit_notice}
                onCheckedChange={(checked) =>
                  setFieldValue("show_first_visit_notice", checked)
                }
              />
            </FormField.Control>
          </div>
          <FormField.Description>
            {t("firstVisit.description")}
          </FormField.Description>
        </FormField>

        {values.show_first_visit_notice && (
          <>
            <FormField state={errors.custom_popup_header ? "error" : "idle"}>
              <FormField.Label
                required
                rightAction={
                  <CharacterCount
                    value={values.custom_popup_header}
                    limit={charLimits.custom_popup_header}
                  />
                }
              >
                {t("noticeHeader.label")}
              </FormField.Label>
              <FormField.Control asChild>
                <InputTypeIn
                  ref={noticeHeaderInputRef}
                  data-label="notice-header-input"
                  clearButton
                  variant={errors.custom_popup_header ? "error" : undefined}
                  value={values.custom_popup_header}
                  onChange={(e) =>
                    setFieldValue("custom_popup_header", e.target.value)
                  }
                />
              </FormField.Control>
              <FormField.Message
                messages={{ error: errors.custom_popup_header as string }}
              />
            </FormField>

            <FormField state={errors.custom_popup_content ? "error" : "idle"}>
              <FormField.Label
                required
                rightAction={
                  <CharacterCount
                    value={values.custom_popup_content}
                    limit={charLimits.custom_popup_content}
                  />
                }
              >
                {t("noticeContent.label")}
              </FormField.Label>
              <FormField.Control asChild>
                <InputTextArea
                  ref={noticeContentInputRef}
                  data-label="notice-content-textarea"
                  rows={3}
                  placeholder={t("markdownContent.placeholder")}
                  variant={errors.custom_popup_content ? "error" : undefined}
                  value={values.custom_popup_content}
                  onChange={(e) =>
                    setFieldValue("custom_popup_content", e.target.value)
                  }
                />
              </FormField.Control>
              <FormField.Message
                messages={{ error: errors.custom_popup_content as string }}
              />
            </FormField>

            <FormField state="idle" className="gap-0">
              <div className="flex justify-between items-center">
                <FormField.Label>{t("consent.label")}</FormField.Label>
                <FormField.Control>
                  <InputSwitch
                    aria-label={t("consent.label")}
                    data-label="require-consent-toggle"
                    checked={values.enable_consent_screen}
                    onCheckedChange={(checked) =>
                      setFieldValue("enable_consent_screen", checked)
                    }
                  />
                </FormField.Control>
              </div>
              <FormField.Description>
                {t("consent.description")}
              </FormField.Description>
            </FormField>

            {values.enable_consent_screen && (
              <FormField
                state={errors.consent_screen_prompt ? "error" : "idle"}
              >
                <FormField.Label
                  required
                  rightAction={
                    <CharacterCount
                      value={values.consent_screen_prompt}
                      limit={charLimits.consent_screen_prompt}
                    />
                  }
                >
                  {t("consentPrompt.label")}
                </FormField.Label>
                <FormField.Control asChild>
                  <InputTextArea
                    ref={consentPromptTextAreaRef}
                    data-label="consent-prompt-textarea"
                    rows={3}
                    placeholder={t("markdownContent.placeholder")}
                    variant={errors.consent_screen_prompt ? "error" : undefined}
                    value={values.consent_screen_prompt}
                    onChange={(e) => {
                      setFieldValue("consent_screen_prompt", e.target.value);
                    }}
                  />
                </FormField.Control>
                <FormField.Message
                  messages={{ error: errors.consent_screen_prompt as string }}
                />
              </FormField>
            )}
          </>
        )}
      </div>

      <div className="flex flex-col gap-4 p-4 bg-background-tint-00 rounded-16">
        <FormField state="idle" className="gap-0">
          <div className="flex justify-between items-center">
            <FormField.Label>{t("announcement.label")}</FormField.Label>
            <FormField.Control>
              <InputSwitch
                aria-label={t("announcement.label")}
                data-label="system-announcement-toggle"
                checked={values.system_announcement_enabled}
                onCheckedChange={(checked) =>
                  setFieldValue("system_announcement_enabled", checked)
                }
              />
            </FormField.Control>
          </div>
          <FormField.Description>
            {t("announcement.description")}
          </FormField.Description>
        </FormField>

        {values.system_announcement_enabled && (
          <>
            <FormField
              state={errors.system_announcement_header ? "error" : "idle"}
            >
              <FormField.Label
                required
                rightAction={
                  <CharacterCount
                    value={values.system_announcement_header}
                    limit={charLimits.system_announcement_header}
                  />
                }
              >
                {t("noticeHeader.label")}
              </FormField.Label>
              <FormField.Control asChild>
                <InputTypeIn
                  ref={systemAnnouncementHeaderInputRef}
                  data-label="system-announcement-header-input"
                  clearButton
                  placeholder={t("announcement.header.placeholder")}
                  variant={
                    errors.system_announcement_header ? "error" : undefined
                  }
                  value={values.system_announcement_header}
                  onChange={(e) =>
                    setFieldValue("system_announcement_header", e.target.value)
                  }
                />
              </FormField.Control>
              <FormField.Message
                messages={{
                  error: errors.system_announcement_header as string,
                }}
              />
            </FormField>

            <FormField
              state={errors.system_announcement_content ? "error" : "idle"}
            >
              <FormField.Label
                required
                rightAction={
                  <CharacterCount
                    value={values.system_announcement_content}
                    limit={charLimits.system_announcement_content}
                  />
                }
              >
                {t("noticeContent.label")}
              </FormField.Label>
              <FormField.Control asChild>
                <InputTextArea
                  ref={systemAnnouncementContentInputRef}
                  data-label="system-announcement-content-textarea"
                  rows={3}
                  placeholder={t("markdownContent.placeholder")}
                  variant={
                    errors.system_announcement_content ? "error" : undefined
                  }
                  value={values.system_announcement_content}
                  onChange={(e) =>
                    setFieldValue("system_announcement_content", e.target.value)
                  }
                />
              </FormField.Control>
              <FormField.Message
                messages={{
                  error: errors.system_announcement_content as string,
                }}
              />
            </FormField>

            <FormField state="idle" className="gap-0">
              <div className="flex justify-between items-center">
                <FormField.Label>
                  {t("announcementPopup.label")}
                </FormField.Label>
                <FormField.Control>
                  <InputSwitch
                    aria-label={t("announcementPopup.label")}
                    data-label="system-announcement-popup-toggle"
                    checked={values.system_announcement_show_as_popup}
                    onCheckedChange={(checked) =>
                      setFieldValue(
                        "system_announcement_show_as_popup",
                        checked
                      )
                    }
                  />
                </FormField.Control>
              </div>
              <FormField.Description>
                {t("announcementPopup.description")}
              </FormField.Description>
            </FormField>
          </>
        )}
      </div>
    </div>
  );
});

function SvgColorSwatch({ size, ...props }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" width={size} height={size} {...props}>
      <rect
        x="1"
        y="1"
        width="14"
        height="14"
        rx="3"
        fill="var(--swatch-color)"
        stroke="var(--border-02)"
      />
    </svg>
  );
}

interface ThemeValues {
  theme_base_color: string;
  theme_accent_color: string;
  theme_contrast: number | null;
}

// Renders after the saved theme's style tag, so the unsaved values win. It
// writes every token, so a cleared field shows stock and not the saved value.
function LiveThemePreview() {
  const { values } = useFormikContext<ThemeValues>();
  return <ThemeColorsStyle colors={themeColorsOf(values)} complete />;
}

type ThemeMode = "light" | "dark";

// Previews either mode without changing the admin's own setting. next-themes
// rewrites the class only on a setting or OS scheme change, so the override
// holds until this field unmounts.
function ThemeModePreviewField() {
  const t = useTranslations("admin.theme");
  const { resolvedTheme } = useTheme();
  const [preview, setPreview] = useState<ThemeMode | null>(null);

  useEffect(() => {
    if (!preview) return;
    const root = document.documentElement;
    const wasDark = root.classList.contains("dark");
    const wasLight = root.classList.contains("light");
    const scheme = root.style.colorScheme;
    root.classList.toggle("dark", preview === "dark");
    root.classList.toggle("light", preview === "light");
    root.style.colorScheme = preview;
    return () => {
      root.classList.toggle("dark", wasDark);
      root.classList.toggle("light", wasLight);
      root.style.colorScheme = scheme;
    };
  }, [preview]);

  const mode: ThemeMode =
    preview ?? (resolvedTheme === "dark" ? "dark" : "light");
  return (
    <FormField state="idle" className="flex-1">
      <FormField.Label>{t("colors.previewMode.label")}</FormField.Label>
      <FormField.Control>
        <Tabs
          value={mode}
          onValueChange={(value) =>
            setPreview(value === "dark" ? "dark" : "light")
          }
        >
          <Tabs.List>
            <Tabs.Trigger value="light" icon={SvgSun}>
              {t("colors.previewMode.light")}
            </Tabs.Trigger>
            <Tabs.Trigger value="dark" icon={SvgMoon}>
              {t("colors.previewMode.dark")}
            </Tabs.Trigger>
          </Tabs.List>
        </Tabs>
      </FormField.Control>
      <FormField.Description>
        {t("colors.previewMode.description")}
      </FormField.Description>
    </FormField>
  );
}

interface ThemeContrastFieldProps {
  enterpriseTier: boolean;
}

function ThemeContrastField({ enterpriseTier }: ThemeContrastFieldProps) {
  const t = useTranslations("admin.theme");
  const { values, setFieldValue } = useFormikContext<ThemeValues>();
  return (
    <FormField state="idle" className="flex-1">
      <FormField.Label>
        {t("colors.contrast.label")}
        {!enterpriseTier && <PlanTag plan={Tier.ENTERPRISE} />}
      </FormField.Label>
      <PaneSlider
        value={values.theme_contrast ?? DEFAULT_CONTRAST}
        min={MIN_CONTRAST}
        max={MAX_CONTRAST}
        step={1}
        disabled={!enterpriseTier}
        aria-label={t("colors.contrast.label")}
        onValueChange={(value) => setFieldValue("theme_contrast", value)}
      />
      <FormField.Description>
        {t("colors.contrast.description")}
      </FormField.Description>
    </FormField>
  );
}

interface ThemeColorFieldProps {
  name: "theme_base_color" | "theme_accent_color";
  label: string;
  description: string;
  placeholder: string;
  inputRef: React.Ref<HTMLInputElement>;
  enterpriseTier: boolean;
}

function ThemeColorField({
  name,
  label,
  description,
  placeholder,
  inputRef,
  enterpriseTier,
}: ThemeColorFieldProps) {
  const t = useTranslations("admin.theme");
  const { values, errors, setFieldValue } = useFormikContext<ThemeValues>();
  const value = values[name];
  const error = errors[name];
  // An empty or invalid field shows the light-mode stock color.
  const shownColor = isHexColor(value) ? value : placeholder;
  const swatchStyle: React.CSSProperties & Record<"--swatch-color", string> = {
    "--swatch-color": shownColor,
  };

  return (
    <FormField state={error ? "error" : "idle"} className="flex-1">
      <FormField.Label>
        {label}
        {!enterpriseTier && <PlanTag plan={Tier.ENTERPRISE} />}
      </FormField.Label>
      <FormField.Control asChild>
        <InputTypeIn
          ref={inputRef}
          data-label={`${name}-input`}
          monospace
          clearButton
          placeholder={placeholder}
          variant={!enterpriseTier ? "disabled" : error ? "error" : undefined}
          leftChildren={
            <div style={swatchStyle}>
              <Popover>
                <Popover.Trigger asChild>
                  <Button
                    icon={SvgColorSwatch}
                    prominence="internal"
                    size="sm"
                    disabled={!enterpriseTier}
                    tooltip={t("colors.picker.tooltip")}
                    aria-label={t("colors.picker.tooltip")}
                  />
                </Popover.Trigger>
                <Popover.Content
                  align="start"
                  padding={2}
                  // A click here bubbles through the portal to the field, which
                  // would take focus and close the picker mid-drag.
                  onClick={(event) => event.preventDefault()}
                >
                  <HexColorPicker
                    color={shownColor}
                    onChange={(color) => setFieldValue(name, color)}
                  />
                </Popover.Content>
              </Popover>
            </div>
          }
          value={value}
          onChange={(e) => setFieldValue(name, e.target.value.trim())}
        />
      </FormField.Control>
      <FormField.Description>{description}</FormField.Description>
      <FormField.Message messages={{ error }} />
    </FormField>
  );
}
