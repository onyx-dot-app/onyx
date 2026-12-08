import type { ConnectionConfiguration } from "@/lib/connectors/types";
import type { CredentialValues } from "@/lib/credentials/types";
import type { ValidSources } from "@/lib/connectors/types/source";
import { listConfigValue, withoutFormOnlyFields } from "@/lib/connectors/utils";

type ConfigField = ConnectionConfiguration["values"][number];
type ConfigValueField = Exclude<ConfigField, { type: "tab" }>;

/** Every config field, tab contents included. Tab selectors are form
 * controls, not config. */
export function configFields(fields: ConfigField[]): ConfigValueField[] {
  return fields.flatMap((field) =>
    field.type === "tab"
      ? field.tabs.flatMap((tab) => configFields(tab.fields))
      : [field]
  );
}

function configFieldNames(fields: ConfigField[]): string[] {
  return configFields(fields).map((field) => field.name);
}

/**
 * The form values with the config values that follow from the chosen
 * credential (`configFromCredential`) laid over them. The checks and the
 * create request read the form through this.
 */
export function withCredentialConfig<Values extends Record<string, unknown>>(
  configuration: ConnectionConfiguration,
  values: Values,
  credential: CredentialValues | null
): Values {
  const derived = configuration.configFromCredential?.(credential);
  return derived === undefined ? values : { ...values, ...derived };
}

/**
 * The form writes a newly chosen credential brings: each field's `initial`
 * value where the field is empty, or where the credential disables the field
 * and holds another value; and the connector name from the credential
 * (`initialConnectorName`) while the name is empty.
 */
export function credentialFieldValues(
  configuration: ConnectionConfiguration,
  values: Record<string, unknown>,
  credential: CredentialValues | null
): Record<string, unknown> {
  const writes: Record<string, unknown> = {};
  for (const field of configFields([
    ...configuration.values,
    ...configuration.advanced_values,
  ])) {
    if (field.type !== "text" && field.type !== "checkbox") continue;
    const initial: string | boolean | undefined =
      typeof field.initial === "function"
        ? field.initial(credential)
        : field.initial;
    if (!initial) continue;
    const disabled: boolean =
      typeof field.disabled === "function"
        ? field.disabled(credential)
        : (field.disabled ?? false);
    const current: unknown = values[field.name];
    if (current === undefined || (disabled && current !== initial)) {
      writes[field.name] = initial;
    }
  }
  const nameKey: string | undefined = configuration.initialConnectorName;
  const name: unknown = nameKey
    ? credential?.credential_json?.[nameKey]
    : undefined;
  if (typeof name === "string" && name !== "" && !values.name) {
    writes.name = name;
  }
  return writes;
}

/**
 * The connector config an unsaved form holds, for a draft check run or plan.
 * It takes only the configuration's own fields without the form-only ones
 * (the realm), and drops blank list entries as the create request does.
 */
export function connectorFormState(
  source: ValidSources,
  configuration: ConnectionConfiguration,
  values: Record<string, unknown>
): Record<string, unknown> {
  const names: string[] = configFieldNames([
    ...configuration.values,
    ...configuration.advanced_values,
  ]);
  const state: Record<string, unknown> = Object.fromEntries(
    names
      .filter((name) => values[name] !== undefined)
      .map((name) => {
        const value: unknown = values[name];
        if (!Array.isArray(value)) return [name, value];
        const entries = value.filter(
          (item) => typeof item !== "string" || item.trim() !== ""
        );
        return [
          name,
          entries.every((entry): entry is string => typeof entry === "string")
            ? listConfigValue(configuration, name, entries)
            : entries,
        ];
      })
  );
  return withoutFormOnlyFields(source, state);
}
