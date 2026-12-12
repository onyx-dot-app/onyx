"use client";

import { useTranslations } from "next-intl";
import { Table } from "@opal/components";
import { operationKey } from "@/sections/integrations/detectApi";

/** The choice of which endpoint lines of a large spec become actions. */
export default function OperationPicker(props: {
  lines: string[];
  selected: ReadonlySet<string>;
  onSelectedChange: (selected: ReadonlySet<string>) => void;
}) {
  const title = useTranslations("admin.integrations.add.rest")(
    "endpoints.title"
  );
  return (
    <Table
      label={title}
      items={props.lines.map((line) => ({ line }))}
      columns={[
        { kind: "qualifier", content: "checkbox" },
        { kind: "data", field: "line", title },
      ]}
      getRowId={(row) => operationKey(row.line)}
      selectionBehavior="multi-select"
      values={props.selected}
      onSelectionChange={props.onSelectedChange}
      footer
    />
  );
}
