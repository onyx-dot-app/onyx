"use client";

import type { RichStr } from "@opal/types";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import ValueWithUnit from "@/views/admin/ServiceStatusPage/ValueWithUnit";

interface StatProps {
  label: string | RichStr;
  value: string;
  unit?: string;
}

/** A summary card's labeled headline value. */
export default function Stat({ label, value, unit }: StatProps) {
  return (
    <Section gap={0.25} alignItems="start" width="full">
      <Text as="p" font="secondary-body" color="text-03">
        {label}
      </Text>
      <ValueWithUnit value={value} unit={unit} size="headline" />
    </Section>
  );
}
