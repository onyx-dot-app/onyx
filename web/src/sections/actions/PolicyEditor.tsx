"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import type { RichStr } from "@opal/types";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { Text, InputSingleSelect } from "@opal/components";
import PolicyToggle, {
  usePolicyOptions,
} from "@/sections/actions/PolicyToggle";
import type { EffectivePolicy } from "@/lib/integrations/types";

export interface PolicyEditorItem {
  id: string;
  name: string;
  description: string;
  defaultPolicy: EffectivePolicy;
  /** Values the admin cannot choose for this item. */
  disabledPolicies?: readonly EffectivePolicy[];
  note?: string | RichStr;
}

interface PolicyEditorProps {
  title: string | RichStr;
  disabled?: boolean;
  onReset: () => void;
  resetLabel: string | RichStr;
  items: PolicyEditorItem[];
  policies: Record<string, EffectivePolicy>;
  onChange: (policies: Record<string, EffectivePolicy>) => void;
  /** Each choice shows its name beside its icon. */
  showLabels?: boolean;
  /** A control before an item's choices, such as Test. */
  itemAction?: (item: PolicyEditorItem) => ReactNode;
}

export default function PolicyEditor({
  title,
  disabled = false,
  onReset,
  resetLabel,
  items,
  policies,
  onChange,
  showLabels = false,
  itemAction,
}: PolicyEditorProps) {
  const copy = useTranslations("actionPolicies");
  const editorCopy = useTranslations("actions.policyEditor");
  const options = usePolicyOptions();
  function accepts(item: PolicyEditorItem, value: EffectivePolicy): boolean {
    return !item.disabledPolicies?.includes(value);
  }

  return (
    <div className="flex flex-col gap-4">
      <Text font="main-ui-action">{title}</Text>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Text font="secondary-body" color="text-03">
          {editorCopy("toolCount", { count: items.length })}
        </Text>
        <div className="ms-auto w-44">
          <InputSingleSelect
            aria-label={copy("setPermissions")}
            placeholder={copy("setPermissions")}
            value=""
            disabled={disabled || items.length === 0}
            options={[
              ...options.map((option) => ({
                value: option.value,
                title: option.label,
                disabled: !items.some((item) => accepts(item, option.value)),
              })),
              {
                options: [{ value: "reset", title: toPlainString(resetLabel) }],
              },
            ]}
            onValueChange={(value) => {
              if (value === "reset") {
                onReset();
                return;
              }
              const picked = options.find(
                (option) => option.value === value
              )?.value;
              if (picked === undefined) return;
              onChange({
                ...policies,
                ...Object.fromEntries(
                  items
                    .filter((item) => accepts(item, picked))
                    .map((item) => [item.id, picked])
                ),
              });
            }}
          />
        </div>
      </div>

      <div className="flex flex-col gap-2">
        {items.length === 0 && (
          <Text font="secondary-body" color="text-03">
            {copy("emptyActions")}
          </Text>
        )}
        {items.map((item) => (
          <div
            key={item.id}
            className="flex items-center justify-between gap-3"
          >
            <div className="flex min-w-0 flex-1 flex-col">
              <Text font="main-ui-action" wordWrap="wrap-anywhere">
                {item.name}
              </Text>
              <Text
                font="secondary-body"
                color="text-03"
                wordWrap="wrap-anywhere"
              >
                {item.description}
              </Text>
              {item.note && (
                <Text font="secondary-body" color="text-02">
                  {item.note}
                </Text>
              )}
            </div>
            {itemAction?.(item)}
            <PolicyToggle
              label={item.name}
              showLabels={showLabels}
              disabled={disabled}
              disabledValues={item.disabledPolicies}
              value={policies[item.id] ?? item.defaultPolicy}
              onChange={(value) => onChange({ ...policies, [item.id]: value })}
            />
          </div>
        ))}
      </div>
    </div>
  );
}
