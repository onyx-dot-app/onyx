"use client";

import { useTranslations } from "next-intl";
import { Table } from "@opal/components";

/** The choice of which endpoint lines of a large spec become actions. Each
 * row is the operation key in `keys` at the index of its line. */
export default function OperationPicker(props: {
  lines: string[];
  keys: string[];
  selected: ReadonlySet<string>;
  onSelectedChange: (selected: ReadonlySet<string>) => void;
}) {
  const title = useTranslations("admin.integrations.add.rest")(
    "endpoints.title"
  );
  return (
    <Table
      label={title}
      items={props.keys.map((key, i) => ({ key, line: props.lines[i] ?? key }))}
      columns={[
        { kind: "qualifier", content: "checkbox" },
        { kind: "data", field: "line", title },
      ]}
      getRowId={(row) => row.key}
      selectionBehavior="multi-select"
      values={props.selected}
      onSelectionChange={props.onSelectedChange}
      footer
    />
  );
}
