import React, { useEffect, useState } from "react";
import CredentialSubText from "@/lib/credentials/components/CredentialFields";
import type { ConnectionConfiguration } from "@/lib/connectors/types";
import type { ConfigurableSources } from "@/lib/connectors/types/source";
import type { CredentialValues } from "@/lib/credentials/types";
import type { StoredReportScope } from "@/lib/connectors/checks/findings";
import { RenderField } from "./FieldRendering";
import { useFormikContext } from "formik";

type ConnectorField = ConnectionConfiguration["values"][number];

export interface ConnectorConfigFieldsProps {
  config: ConnectionConfiguration;
  values: any;
  connector: ConfigurableSources;
  currentCredential: CredentialValues | null;
  /** The stored check reports that can list a field's options. */
  reportScope: StoredReportScope | null;
}

/** Whether the form shows the field for these values. */
export function isFieldVisible(
  field: ConnectorField,
  values: Record<string, unknown>,
  currentCredential: CredentialValues | null
): boolean {
  return (
    !field.hidden &&
    (!field.visibleCondition ||
      field.visibleCondition(values, currentCredential))
  );
}

/**
 * The config fields the form shows for these values. Advanced fields are all
 * optional, so they sit in the same flat list instead of behind a toggle; a
 * field's own visibleCondition still applies.
 */
export function visibleConnectorFields(
  config: ConnectionConfiguration,
  values: Record<string, unknown>,
  currentCredential: CredentialValues | null
): ConnectorField[] {
  const showAdvanced: boolean =
    !config.advancedValuesVisibleCondition ||
    config.advancedValuesVisibleCondition(values, currentCredential);
  return [
    ...config.values,
    ...(showAdvanced ? config.advanced_values : []),
  ].filter((field) => isFieldVisible(field, values, currentCredential));
}

export default function ConnectorConfigFields({
  config,
  values,
  connector,
  currentCredential,
  reportScope,
}: ConnectorConfigFieldsProps) {
  const { setFieldValue } = useFormikContext<any>(); // Get Formik's context functions

  const [connectorNameInitialized, setConnectorNameInitialized] =
    useState(false);

  let initialConnectorName = "";
  if (config.initialConnectorName) {
    initialConnectorName =
      currentCredential?.credential_json?.[config.initialConnectorName] ?? "";
  }

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- carries the OAuth account site name into the form once
  useEffect(() => {
    const field_value = values["name"];
    if (initialConnectorName && !connectorNameInitialized && !field_value) {
      setFieldValue("name", initialConnectorName);
      setConnectorNameInitialized(true);
    }
  }, [initialConnectorName, setFieldValue, values]);

  const visibleFields: ConnectorField[] = visibleConnectorFields(
    config,
    values,
    currentCredential
  );

  return (
    <>
      {config.subtext && (
        <CredentialSubText>{config.subtext}</CredentialSubText>
      )}

      {visibleFields.map((field) => (
        <RenderField
          key={field.name}
          field={field}
          values={values}
          connector={connector}
          currentCredential={currentCredential}
          reportScope={reportScope}
        />
      ))}
    </>
  );
}
