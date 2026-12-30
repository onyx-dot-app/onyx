import { Card, Text } from "@opal/components";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";

export interface UsageStat {
  label: string | RichStr;
  value: string;
  /** One line under the value. A cut line shows in full in a tooltip. */
  detail?: string | RichStr;
}

interface UsageStatsProps {
  stats: UsageStat[];
}

/** The totals of a usage panel, as one card of labelled numbers. */
export default function UsageStats({ stats }: UsageStatsProps) {
  return (
    <Card border="solid" rounding={4} padding={3}>
      <Section flexDirection="row" alignItems="start" wrap gap={8} height="fit">
        {stats.map((stat) => (
          <Section
            key={toPlainString(stat.label)}
            alignItems="start"
            gap={1}
            // Columns of one width that can get narrow, so a long detail line
            // is cut and shows in full in its tooltip.
            width="auto"
            grow={1}
            basis={10}
            shrink
            height="fit"
          >
            <Text as="p" font="secondary-body" color="text-03">
              {stat.label}
            </Text>
            <Section alignItems="start" gap={0.5} height="fit">
              {/* Text has no setting for digits of one width. */}
              <div className="tabular-nums">
                <Text as="p" font="heading-section">
                  {stat.value}
                </Text>
              </div>
              {stat.detail !== undefined && (
                <Text
                  as="p"
                  font="figure-small-label"
                  color="text-02"
                  maxLines={1}
                  overflowTooltip
                >
                  {stat.detail}
                </Text>
              )}
            </Section>
          </Section>
        ))}
      </Section>
    </Card>
  );
}
