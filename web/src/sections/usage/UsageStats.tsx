import { Card, Text } from "@opal/components";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { CardGrid, Section } from "@opal/layouts";
import { LineLoader } from "@opal/loaders";
import { useOpalStrings } from "@opal/strings";
import type { RichStr } from "@opal/types";

export interface UsageStat {
  label: string | RichStr;
  /** A cut value shows in full in a tooltip. */
  value: string;
  /** One line under the value. A cut line shows in full in a tooltip. */
  detail?: string | RichStr;
}

interface UsageStatsProps {
  stats: UsageStat[];
  /**
   * The values are not known yet. Each value is a shimmer line, and the
   * labels and the lines under the values stay. @default false
   */
  loading?: boolean;
}

/** The totals of a usage panel, as one card of labelled figures, four across. */
export default function UsageStats({
  stats,
  loading = false,
}: UsageStatsProps) {
  const strings = useOpalStrings();
  return (
    <Card border="solid" rounding={4} padding={3}>
      <span role="status" className="sr-only">
        {loading ? strings.loading : ""}
      </span>
      <CardGrid columns="two-to-four" gap={4} columnGap={6}>
        {stats.map((stat) => (
          <Section
            key={toPlainString(stat.label)}
            alignItems="stretch"
            gap={1}
            height="fit"
            // A grid cell is as wide as its text unless its minimum is zero.
            // Zero lets a long value or detail line be cut.
            minWidth={0}
          >
            <Text as="p" font="secondary-action" color="text-03">
              {stat.label}
            </Text>
            <Section alignItems="stretch" gap={0} height="fit">
              {loading ? (
                // One status for the card, not one for each figure.
                <div aria-hidden="true">
                  <LineLoader width="1/2" height={7} />
                </div>
              ) : (
                // Text has no setting for digits of one width.
                <div className="tabular-nums">
                  <Text
                    as="p"
                    font="heading-section"
                    maxLines={1}
                    overflowTooltip
                  >
                    {stat.value}
                  </Text>
                </div>
              )}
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
      </CardGrid>
    </Card>
  );
}
