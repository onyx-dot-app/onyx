"use client";

import { prefersReducedMotion } from "@opal/utils";
import { useTranslations } from "next-intl";
import {
  Card,
  Divider,
  Fold,
  InputTextArea,
  InputTypeIn,
  InputSwitch,
  Tabs,
} from "@opal/components";
import Preview from "@/app/ee/admin/theme/Preview";
import CharacterCount from "@/refresh-components/CharacterCount";
import { InputColor, InputImage, InputKeyValue } from "@opal/components";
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
import { SvgMoon, SvgSun } from "@opal/icons";
import { usePlans, useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { InputHorizontal, InputVertical, Section } from "@opal/layouts";
import { ThemeColorsStyle } from "@/lib/settings/components";
import {
  DEFAULT_CONTRAST,
  MAX_CONTRAST,
  MIN_CONTRAST,
  STOCK_ACCENT_COLOR,
  STOCK_BASE_COLOR,
  themeColorsOf,
} from "@/lib/settings/themeColors";
import { PaneSlider } from "@/sections/model-selector/setting-controls";
import type { RichStr } from "@opal/types";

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
  const { values, errors, touched, setFieldValue, setFieldTouched } =
    useFormikContext<any>();
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  function errorOf(name: string): string | undefined {
    // A message shows after the user leaves the field, as in other forms.
    const error = touched[name] ? errors[name] : undefined;
    return typeof error === "string" ? error : undefined;
  }
  const plans = usePlans();
  const enterpriseTag = !enterpriseTier
    ? plans[Tier.ENTERPRISE].tag
    : undefined;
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

  // With `name`, leaving the control also marks that Formik field as touched.
  const getPreviewHandlers = (
    target: PreviewHighlightTarget,
    name?: string
  ) => ({
    onFocus: () => setFocusedPreviewTarget(target),
    onBlur: () => {
      setFocusedPreviewTarget((cur) => (cur === target ? null : cur));
      if (name) setFieldTouched(name);
    },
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
    <Section alignItems="stretch">
      <input
        type="file"
        ref={fileInputRef}
        onChange={handleFileChange}
        accept="image/png,image/jpeg,image/jpg"
        style={{ display: "none" }}
      />

      <Section flexDirection="row" alignItems="center" gap={10}>
        <Section alignItems="stretch">
          <InputVertical
            title={t("appName.label")}
            subDescription={t("appName.description")}
            rightChildren={
              <CharacterCount
                value={values.application_name}
                limit={charLimits.application_name}
              />
            }
            withLabel="application_name"
          >
            <InputTypeIn
              ref={applicationNameInputRef}
              id="application_name"
              data-label="application-name-input"
              clearButton
              variant={errorOf("application_name") ? "error" : undefined}
              value={values.application_name}
              {...getPreviewHandlers("sidebar", "application_name")}
              onChange={(e) =>
                setFieldValue("application_name", e.target.value)
              }
            />
          </InputVertical>

          <InputVertical
            title={t("logoStyle.label")}
            subDescription={t("logoStyle.description")}
          >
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
          </InputVertical>
        </Section>

        <Section width="fit">
          <InputVertical title={t("logo.label")}>
            <InputImage
              src={logoSrc}
              onEdit={handleLogoEdit}
              editLabel={t("logo.updateButton.label")}
              onDrop={(file) => {
                setSelectedLogo(file);
                setFieldValue("use_custom_logo", true);
              }}
              onRemove={handleLogoRemove}
            />
          </InputVertical>
        </Section>
      </Section>

      <LiveThemePreview />
      <Section flexDirection="row" alignItems="start" gap={2}>
        <FieldColumn>
          <ThemeColorField
            name="theme_base_color"
            label={t("colors.base.label")}
            description={t("colors.base.description")}
            placeholder={STOCK_BASE_COLOR}
            inputRef={baseColorInputRef}
            enterpriseTier={enterpriseTier}
          />
        </FieldColumn>
        <FieldColumn>
          <ThemeColorField
            name="theme_accent_color"
            label={t("colors.accent.label")}
            description={t("colors.accent.description")}
            placeholder={STOCK_ACCENT_COLOR}
            inputRef={accentColorInputRef}
            enterpriseTier={enterpriseTier}
          />
        </FieldColumn>
      </Section>
      <Section flexDirection="row" alignItems="start" gap={2}>
        <FieldColumn>
          <ThemeContrastField enterpriseTier={enterpriseTier} />
        </FieldColumn>
        <FieldColumn>
          <ThemeModePreviewField />
        </FieldColumn>
      </Section>
      <UserThemeColorsField enterpriseTier={enterpriseTier} />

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

      <InputVertical
        title={t("greeting.label")}
        subDescription={t("greeting.description")}
        rightChildren={
          <CharacterCount
            value={values.custom_greeting_message}
            limit={charLimits.custom_greeting_message}
          />
        }
        withLabel="custom_greeting_message"
      >
        <InputTypeIn
          ref={greetingMessageInputRef}
          id="custom_greeting_message"
          data-label="greeting-message-input"
          clearButton
          variant={errorOf("custom_greeting_message") ? "error" : undefined}
          value={values.custom_greeting_message}
          {...getPreviewHandlers("greeting", "custom_greeting_message")}
          onChange={(e) =>
            setFieldValue("custom_greeting_message", e.target.value)
          }
        />
      </InputVertical>

      <InputVertical
        title={t("chatHeader.label")}
        rightChildren={
          <CharacterCount
            value={values.custom_header_content}
            limit={charLimits.custom_header_content}
          />
        }
        withLabel="custom_header_content"
      >
        <InputTypeIn
          ref={headerContentInputRef}
          id="custom_header_content"
          data-label="chat-header-input"
          clearButton
          variant={errorOf("custom_header_content") ? "error" : undefined}
          value={values.custom_header_content}
          {...getPreviewHandlers("chat_header", "custom_header_content")}
          onChange={(e) =>
            setFieldValue("custom_header_content", e.target.value)
          }
        />
      </InputVertical>

      <InputVertical
        title={t("chatFooter.label")}
        subDescription={t("chatFooter.description")}
        rightChildren={
          <CharacterCount
            value={values.custom_lower_disclaimer_content}
            limit={charLimits.custom_lower_disclaimer_content}
          />
        }
        withLabel="custom_lower_disclaimer_content"
      >
        <InputTextArea
          ref={lowerDisclaimerInputRef}
          id="custom_lower_disclaimer_content"
          data-label="chat-footer-textarea"
          rows={3}
          placeholder={t("markdownContent.placeholder")}
          variant={
            errorOf("custom_lower_disclaimer_content") ? "error" : undefined
          }
          value={values.custom_lower_disclaimer_content}
          {...getPreviewHandlers(
            "chat_footer",
            "custom_lower_disclaimer_content"
          )}
          onChange={(e) =>
            setFieldValue("custom_lower_disclaimer_content", e.target.value)
          }
        />
      </InputVertical>

      <InputVertical
        title={t("loginSubtitle.label")}
        subDescription={t("loginSubtitle.description")}
        rightChildren={
          <CharacterCount
            value={values.custom_login_subtitle}
            limit={charLimits.custom_login_subtitle}
          />
        }
        withLabel="custom_login_subtitle"
      >
        <InputTypeIn
          ref={loginSubtitleInputRef}
          id="custom_login_subtitle"
          onBlur={() => setFieldTouched("custom_login_subtitle")}
          data-label="login-subtitle-input"
          clearButton
          placeholder={tAuth("login.welcomeSubtitle.text")}
          variant={errorOf("custom_login_subtitle") ? "error" : undefined}
          value={values.custom_login_subtitle}
          onChange={(e) =>
            setFieldValue("custom_login_subtitle", e.target.value)
          }
        />
      </InputVertical>

      <InputVertical
        title={t("helpLink.label")}
        tag={enterpriseTag}
        subDescription={t("helpLink.description")}
        disabled={!enterpriseTier}
        disabledTooltip={t("helpLink.enterpriseTooltip")}
      >
        <InputKeyValue
          keyPlaceholder={t("placeholders.helpUrl")}
          valuePlaceholder={t("helpLinkLabel.placeholder")}
          item={{
            key: values.custom_help_link_url,
            value: values.custom_help_link_label,
          }}
          onChange={(next) => {
            setFieldValue("custom_help_link_url", next.key);
            setFieldValue("custom_help_link_label", next.value);
          }}
          keyError={errorOf("custom_help_link_url")}
          keyProps={{
            ref: customHelpLinkUrlInputRef,
            "data-label": "custom-help-link-url-input",
            "aria-label": t("helpLink.label"),
            onBlur: () => setFieldTouched("custom_help_link_url"),
          }}
          valueProps={{
            "data-label": "custom-help-link-label-input",
            "aria-label": t("helpLinkLabel.label"),
          }}
        />
      </InputVertical>

      <Divider />

      <Card border="solid" rounding={4}>
        <Section gap={0} alignItems="stretch">
          <InputHorizontal
            title={t("firstVisit.label")}
            description={t("firstVisit.description")}
            withLabel
          >
            <InputSwitch
              data-label="first-visit-notice-toggle"
              checked={values.show_first_visit_notice}
              onCheckedChange={(checked) =>
                setFieldValue("show_first_visit_notice", checked)
              }
            />
          </InputHorizontal>

          <Fold open={Boolean(values.show_first_visit_notice)}>
            <Section gap={0} alignItems="stretch" height="auto">
              <Section
                alignItems="stretch"
                height="auto"
                padding={[4, 0, 0, 0]}
              >
                <InputVertical
                  title={t("noticeHeader.label")}
                  rightChildren={
                    <CharacterCount
                      value={values.custom_popup_header}
                      limit={charLimits.custom_popup_header}
                    />
                  }
                  withLabel="custom_popup_header"
                >
                  <InputTypeIn
                    ref={noticeHeaderInputRef}
                    id="custom_popup_header"
                    onBlur={() => setFieldTouched("custom_popup_header")}
                    data-label="notice-header-input"
                    clearButton
                    variant={
                      errorOf("custom_popup_header") ? "error" : undefined
                    }
                    value={values.custom_popup_header}
                    onChange={(e) =>
                      setFieldValue("custom_popup_header", e.target.value)
                    }
                  />
                </InputVertical>

                <InputVertical
                  title={t("noticeContent.label")}
                  rightChildren={
                    <CharacterCount
                      value={values.custom_popup_content}
                      limit={charLimits.custom_popup_content}
                    />
                  }
                  withLabel="custom_popup_content"
                >
                  <InputTextArea
                    ref={noticeContentInputRef}
                    id="custom_popup_content"
                    onBlur={() => setFieldTouched("custom_popup_content")}
                    data-label="notice-content-textarea"
                    rows={3}
                    placeholder={t("markdownContent.placeholder")}
                    variant={
                      errorOf("custom_popup_content") ? "error" : undefined
                    }
                    value={values.custom_popup_content}
                    onChange={(e) =>
                      setFieldValue("custom_popup_content", e.target.value)
                    }
                  />
                </InputVertical>

                <InputHorizontal
                  title={t("consent.label")}
                  description={t("consent.description")}
                  withLabel
                >
                  <InputSwitch
                    data-label="require-consent-toggle"
                    checked={values.enable_consent_screen}
                    onCheckedChange={(checked) =>
                      setFieldValue("enable_consent_screen", checked)
                    }
                  />
                </InputHorizontal>
              </Section>
              <Fold open={Boolean(values.enable_consent_screen)}>
                <Section
                  alignItems="stretch"
                  height="auto"
                  padding={[4, 0, 0, 0]}
                >
                  <InputVertical
                    title={t("consentPrompt.label")}
                    rightChildren={
                      <CharacterCount
                        value={values.consent_screen_prompt}
                        limit={charLimits.consent_screen_prompt}
                      />
                    }
                    withLabel="consent_screen_prompt"
                  >
                    <InputTextArea
                      ref={consentPromptTextAreaRef}
                      id="consent_screen_prompt"
                      onBlur={() => setFieldTouched("consent_screen_prompt")}
                      data-label="consent-prompt-textarea"
                      rows={3}
                      placeholder={t("markdownContent.placeholder")}
                      variant={
                        errorOf("consent_screen_prompt") ? "error" : undefined
                      }
                      value={values.consent_screen_prompt}
                      onChange={(e) =>
                        setFieldValue("consent_screen_prompt", e.target.value)
                      }
                    />
                  </InputVertical>
                </Section>
              </Fold>
            </Section>
          </Fold>
        </Section>
      </Card>

      <Card border="solid" rounding={4}>
        <Section gap={0} alignItems="stretch">
          <InputHorizontal
            title={t("announcement.label")}
            description={t("announcement.description")}
            withLabel
          >
            <InputSwitch
              data-label="system-announcement-toggle"
              checked={values.system_announcement_enabled}
              onCheckedChange={(checked) =>
                setFieldValue("system_announcement_enabled", checked)
              }
            />
          </InputHorizontal>

          <Fold open={Boolean(values.system_announcement_enabled)}>
            <Section alignItems="stretch" height="auto" padding={[4, 0, 0, 0]}>
              <InputVertical
                title={t("noticeHeader.label")}
                rightChildren={
                  <CharacterCount
                    value={values.system_announcement_header}
                    limit={charLimits.system_announcement_header}
                  />
                }
                withLabel="system_announcement_header"
              >
                <InputTypeIn
                  ref={systemAnnouncementHeaderInputRef}
                  id="system_announcement_header"
                  onBlur={() => setFieldTouched("system_announcement_header")}
                  data-label="system-announcement-header-input"
                  clearButton
                  placeholder={t("announcement.header.placeholder")}
                  variant={
                    errorOf("system_announcement_header") ? "error" : undefined
                  }
                  value={values.system_announcement_header}
                  onChange={(e) =>
                    setFieldValue("system_announcement_header", e.target.value)
                  }
                />
              </InputVertical>

              <InputVertical
                title={t("noticeContent.label")}
                rightChildren={
                  <CharacterCount
                    value={values.system_announcement_content}
                    limit={charLimits.system_announcement_content}
                  />
                }
                withLabel="system_announcement_content"
              >
                <InputTextArea
                  ref={systemAnnouncementContentInputRef}
                  id="system_announcement_content"
                  onBlur={() => setFieldTouched("system_announcement_content")}
                  data-label="system-announcement-content-textarea"
                  rows={3}
                  placeholder={t("markdownContent.placeholder")}
                  variant={
                    errorOf("system_announcement_content") ? "error" : undefined
                  }
                  value={values.system_announcement_content}
                  onChange={(e) =>
                    setFieldValue("system_announcement_content", e.target.value)
                  }
                />
              </InputVertical>

              <InputHorizontal
                title={t("announcementPopup.label")}
                description={t("announcementPopup.description")}
                withLabel
              >
                <InputSwitch
                  data-label="system-announcement-popup-toggle"
                  checked={values.system_announcement_show_as_popup}
                  onCheckedChange={(checked) =>
                    setFieldValue("system_announcement_show_as_popup", checked)
                  }
                />
              </InputHorizontal>
            </Section>
          </Fold>
        </Section>
      </Card>
    </Section>
  );
});

interface FieldColumnProps {
  children: React.ReactNode;
}

/** One of two fields side by side. Each starts at the top at its own height. */
function FieldColumn({ children }: FieldColumnProps) {
  return (
    <Section height="fit" justifyContent="start" alignItems="stretch">
      {children}
    </Section>
  );
}

interface ThemeValues {
  theme_base_color: string;
  theme_accent_color: string;
  theme_contrast: number | null;
  allow_user_theme_colors: boolean;
}

// Renders after the saved theme's style tag, so the unsaved values win. It
// writes every token, so a cleared field shows stock and not the saved value.
function LiveThemePreview() {
  const { values } = useFormikContext<ThemeValues>();
  return <ThemeColorsStyle colors={themeColorsOf(values)} complete />;
}

type ThemeMode = "light" | "dark";

function applyMode(mode: ThemeMode) {
  const root = document.documentElement;
  root.classList.toggle("dark", mode === "dark");
  root.classList.toggle("light", mode === "light");
  root.style.colorScheme = mode;
}

// Previews either mode without changing the admin's own setting. A change of
// the admin's mode (such as an OS switch) reapplies the preview over it.
function ThemeModePreviewField() {
  const t = useTranslations("admin.theme");
  const { resolvedTheme } = useTheme();
  const [preview, setPreview] = useState<ThemeMode | null>(null);
  const userMode: ThemeMode = resolvedTheme === "dark" ? "dark" : "light";
  // Declared before the preview effect so cleanup restores the latest mode.
  const userModeRef = useRef(userMode);
  useEffect(() => {
    userModeRef.current = userMode;
  }, [userMode]);

  useEffect(() => {
    if (!preview) return;
    applyMode(preview);
    return () => applyMode(userModeRef.current);
  }, [preview, userMode]);

  const mode: ThemeMode = preview ?? userMode;
  return (
    <InputVertical
      title={t("colors.previewMode.label")}
      subDescription={t("colors.previewMode.description")}
    >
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
    </InputVertical>
  );
}

interface TierFieldProps {
  enterpriseTier: boolean;
}

/** Whether each user gets the Colors section in their own settings. */
function UserThemeColorsField({ enterpriseTier }: TierFieldProps) {
  const t = useTranslations("admin.theme");
  const plans = usePlans();
  const { values, setFieldValue } = useFormikContext<ThemeValues>();
  return (
    <InputHorizontal
      title={t("colors.userColors.label")}
      tag={!enterpriseTier ? plans[Tier.ENTERPRISE].tag : undefined}
      description={t("colors.userColors.description")}
      withLabel
      disabled={!enterpriseTier}
      disabledTooltip={t("colors.enterpriseTooltip")}
    >
      <InputSwitch
        data-label="user-theme-colors-toggle"
        checked={values.allow_user_theme_colors}
        onCheckedChange={(checked) =>
          setFieldValue("allow_user_theme_colors", checked)
        }
      />
    </InputHorizontal>
  );
}

function ThemeContrastField({ enterpriseTier }: TierFieldProps) {
  const t = useTranslations("admin.theme");
  const plans = usePlans();
  const { values, setFieldValue } = useFormikContext<ThemeValues>();
  return (
    <InputVertical
      title={t("colors.contrast.label")}
      tag={!enterpriseTier ? plans[Tier.ENTERPRISE].tag : undefined}
      subDescription={t("colors.contrast.description")}
      disabled={!enterpriseTier}
      disabledTooltip={t("colors.enterpriseTooltip")}
    >
      <PaneSlider
        value={values.theme_contrast ?? DEFAULT_CONTRAST}
        min={MIN_CONTRAST}
        max={MAX_CONTRAST}
        step={1}
        disabled={!enterpriseTier}
        aria-label={t("colors.contrast.label")}
        onValueChange={(value) => setFieldValue("theme_contrast", value)}
      />
    </InputVertical>
  );
}

interface ThemeColorFieldProps extends TierFieldProps {
  name: "theme_base_color" | "theme_accent_color";
  label: string | RichStr;
  description: string | RichStr;
  placeholder: string;
  inputRef: React.Ref<HTMLInputElement>;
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
  const plans = usePlans();
  const { values, errors, touched, setFieldValue, setFieldTouched } =
    useFormikContext<ThemeValues>();
  const error = touched[name] ? errors[name] : undefined;

  return (
    <InputVertical
      title={label}
      tag={!enterpriseTier ? plans[Tier.ENTERPRISE].tag : undefined}
      subDescription={description}
      disabled={!enterpriseTier}
      disabledTooltip={t("colors.enterpriseTooltip")}
      withLabel={name}
    >
      <InputColor
        ref={inputRef}
        id={name}
        onBlur={() => setFieldTouched(name)}
        data-label={`${name}-input`}
        placeholder={placeholder}
        disabled={!enterpriseTier}
        variant={error ? "error" : undefined}
        value={values[name]}
        onChange={(value) => setFieldValue(name, value)}
      />
    </InputVertical>
  );
}
