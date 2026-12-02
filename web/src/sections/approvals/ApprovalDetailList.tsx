import { Fragment } from "react";

import { Text } from "@opal/components";

export interface ApprovalDetailRow {
  id: string;
  label: string;
  value: React.ReactNode;
}

interface ApprovalDetailListProps {
  rows: ApprovalDetailRow[];
}

/** The labelled rows of an approval request's details. */
export default function ApprovalDetailList({ rows }: ApprovalDetailListProps) {
  return (
    // The label column sizes to the widest label, up to 10rem; a longer label
    // is cut and shows in full in a tooltip.
    <dl className="m-0 grid grid-cols-[minmax(0,max-content)_minmax(0,1fr)] items-baseline gap-x-3 gap-y-1">
      {rows.map((row) => (
        <Fragment key={row.id}>
          <dt className="max-w-40 min-w-0">
            <Text
              as="p"
              font="secondary-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
            >
              {row.label}
            </Text>
          </dt>
          <dd className="m-0 min-w-0">{row.value}</dd>
        </Fragment>
      ))}
    </dl>
  );
}
