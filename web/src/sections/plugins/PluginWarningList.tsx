import { Text } from "@opal/components";
import { Section } from "@opal/layouts";

interface PluginWarningListProps {
  /** The server's sentences: each says what Onyx skips or reads another way. */
  warnings: readonly string[];
}

/** What Onyx skips of a plugin, one muted line for each warning. The plugin
 * still works, so the lines do not use a status color. */
export default function PluginWarningList({
  warnings,
}: PluginWarningListProps) {
  if (warnings.length === 0) return null;
  return (
    <Section gap={1} alignItems="stretch" height="auto">
      {warnings.map((warning, index) => (
        // The server can repeat a sentence, so the text alone is not a key.
        <Text
          key={`${index}:${warning}`}
          as="p"
          font="secondary-body"
          color="text-03"
        >
          {warning}
        </Text>
      ))}
    </Section>
  );
}
