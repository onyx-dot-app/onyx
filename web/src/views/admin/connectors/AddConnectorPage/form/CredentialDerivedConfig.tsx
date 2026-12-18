"use client";

import { useEffect } from "react";
import { useFormikContext } from "formik";
import type { ConnectionConfiguration } from "@/lib/connectors/types";
import type { CredentialValues } from "@/lib/credentials/types";

export interface CredentialDerivedConfigProps {
  configuration: ConnectionConfiguration;
  /** A saved credential or a typed account: both carry their values. */
  credential: CredentialValues | null;
}

/**
 * Sets the config values that follow from the picked credential
 * (`configFromCredential`) whenever the credential changes. Renders nothing.
 */
export function CredentialDerivedConfig({
  configuration,
  credential,
}: CredentialDerivedConfigProps) {
  const { setFieldValue } = useFormikContext<Record<string, unknown>>();
  const derived = configuration.configFromCredential?.(credential) ?? {};
  // `derivedKey` holds everything the effect writes, so equal values are not
  // written again.
  const derivedKey = JSON.stringify(derived);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps credential-derived binding fields in the form seen by connector checks
  useEffect(() => {
    for (const [name, value] of Object.entries(derived)) {
      void setFieldValue(name, value);
    }
  }, [derivedKey]);

  return null;
}
