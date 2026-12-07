import { Text } from "@opal/components";
import { Section } from "@opal/layouts";

interface AuthNoticeProps {
  title: string;
  description: string;
  /** Shown under the description. */
  details?: React.ReactNode;
  /** The next steps: buttons or a short form, stacked at full width. */
  children: React.ReactNode;
  /** Shown under the next steps. */
  footer?: React.ReactNode;
}

/** An auth page that says one thing and offers next steps: a heading, one line and the buttons or form. */
export default function AuthNotice({
  title,
  description,
  details,
  children,
  footer,
}: AuthNoticeProps) {
  return (
    <Section alignItems="stretch" gap={6} height="fit">
      <Section alignItems="start" gap={1} height="fit">
        <Text as="p" font="heading-headline" color="text-05">
          {title}
        </Text>
        <Text as="p" font="main-ui-muted" color="text-03">
          {description}
        </Text>
        {details}
      </Section>
      <Section alignItems="stretch" gap={2} height="fit">
        {children}
      </Section>
      {footer}
    </Section>
  );
}
