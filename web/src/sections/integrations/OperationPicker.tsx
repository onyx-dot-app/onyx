"use client";

import { useTranslations } from "next-intl";
import { Table } from "@opal/components";
import EndpointLine from "@/sections/integrations/EndpointLine";

/** The choice of which endpoint lines of a large spec become actions. Each
 * row is the operation key in `keys` at the index of its line. While `busy`,
 * the request already has the selection, so the rows cannot change. */
export default function OperationPicker(props: {
  lines: string[];
  keys: string[];
  selected: ReadonlySet<string>;
  onSelectedChange: (selected: ReadonlySet<string>) => void;
  busy?: boolean;
}) {
  const t = useTranslations("admin.integrations.add");
  const title = t("rest.endpoints.title");
  const busyReason = props.busy ? t("adding") : null;
  return (
    <Table
      label={title}
      items={props.keys.map((key, i) => ({ key, line: props.lines[i] ?? key }))}
      columns={[
        {
          kind: "qualifier",
          content: "checkbox",
          selectDisabledReason: () => busyReason,
        },
        {
          kind: "data",
          field: "line",
          title,
          truncate: true,
          cell: (line) => <EndpointLine line={line} />,
        },
      ]}
      getRowId={(row) => row.key}
      selectionBehavior="multi-select"
      values={props.selected}
      onSelectionChange={(selected) => {
        if (!props.busy) props.onSelectedChange(selected);
      }}
      footer
    />
  );
}
