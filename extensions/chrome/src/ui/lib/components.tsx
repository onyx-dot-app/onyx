import type { ReactNode } from "react";
import { Button, Card, Text } from "@opal/components";
import { SvgMoon, SvgSun } from "@opal/icons";
import { SvgOnyxLogo } from "@opal/logos";
import { Section } from "@opal/layouts";
import { useTheme } from "@/lib/theme";

interface PageHeaderProps {
  title: string;
  subtitle?: string;
  /** Shows a button that switches between light and dark. */
  themeToggle?: boolean;
}

export function PageHeader({ title, subtitle, themeToggle = false }: PageHeaderProps) {
  return (
    <Section flexDirection="row" justifyContent="between" alignItems="center" height="fit">
      <Section flexDirection="row" gap={3} justifyContent="start" height="fit" width="fit">
        <SvgOnyxLogo size={28} />
        <Section gap={0} alignItems="start" height="fit" width="fit">
          <Text font="heading-section" color="text-05">
            {title}
          </Text>
          {subtitle ? (
            <Text font="secondary-body" color="text-03">
              {subtitle}
            </Text>
          ) : null}
        </Section>
      </Section>
      {themeToggle ? <ThemeToggle /> : null}
    </Section>
  );
}

function ThemeToggle() {
  const [theme, setTheme] = useTheme();
  const next = theme === "dark" ? "light" : "dark";
  return (
    <Button
      prominence="tertiary"
      icon={theme === "dark" ? SvgMoon : SvgSun}
      tooltip={`Use the ${next} theme`}
      aria-label={`Use the ${next} theme`}
      onClick={() => setTheme(next)}
    />
  );
}

interface SettingsCardProps {
  title?: string;
  children: ReactNode;
}

export function SettingsCard({ title, children }: SettingsCardProps) {
  return (
    <Card padding={4} border="solid">
      <Section gap={3} alignItems="stretch" height="fit">
        {title ? (
          <Text font="main-ui-action" color="text-05">
            {title}
          </Text>
        ) : null}
        {children}
      </Section>
    </Card>
  );
}

interface SettingRowProps {
  label: string;
  /** The id of the control, so that the label names it. */
  inputId?: string;
  description?: string;
  children?: ReactNode;
}

export function SettingRow({ label, inputId, description, children }: SettingRowProps) {
  const text = (
    <Text font="main-ui-body" color="text-04">
      {label}
    </Text>
  );
  return (
    <Section flexDirection="row" justifyContent="between" alignItems="center" gap={3} height="fit">
      <Section gap={0.5} alignItems="start" height="fit">
        {inputId ? <label htmlFor={inputId}>{text}</label> : text}
        {description ? (
          <Text font="secondary-body" color="text-03">
            {description}
          </Text>
        ) : null}
      </Section>
      {children}
    </Section>
  );
}

export function ManagedNote() {
  return (
    <Text font="secondary-body" color="text-03">
      Managed by your organization.
    </Text>
  );
}
