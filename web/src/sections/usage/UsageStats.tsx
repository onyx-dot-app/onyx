import { Card, Text } from "@opal/components";
import { Section } from "@opal/layouts";

export interface UsageStat {
  label: string;
  value: string;
  /** One line under the value. A cut line shows in full in a tooltip. */
  detail?: string;
}

interface UsageStatsProps {
  stats: UsageStat[];
}

/** The totals of a usage panel, as one card of labelled numbers. */
export default function UsageStats({ stats }: UsageStatsProps) {
  return (
    <Card border="solid" rounding={4} padding={3}>
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="start"
        wrap
        gap={8}
        height="fit"
      >
        {stats.map((stat) => (
          <Section
            key={stat.label}
            alignItems="start"
            gap={1}
            width="fit"
            height="fit"
          >
            <Text as="p" font="secondary-body" color="text-03">
              {stat.label}
            </Text>
            <Section alignItems="start" gap={0.5} width="fit" height="fit">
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
