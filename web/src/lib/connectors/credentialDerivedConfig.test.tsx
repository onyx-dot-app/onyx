import { connectorConfigs } from "@/lib/connectors/connectors";
import {
  connectorFormState,
  withCredentialConfig,
} from "@/lib/connectors/checks/formState";
import { createConnectorInitialValues } from "@/lib/connectors/utils";
import { ValidSources } from "@/lib/connectors/types/source";
import type { CredentialValues } from "@/lib/credentials/types";

function driveState(
  credential: CredentialValues | null
): Record<string, unknown> {
  const configuration = connectorConfigs.google_drive;
  return connectorFormState(
    ValidSources.GoogleDrive,
    configuration,
    withCredentialConfig(
      configuration,
      createConnectorInitialValues(ValidSources.GoogleDrive),
      credential
    )
  );
}

test("the Drive form takes the credential kind from the picked credential", () => {
  // The checks send it, though the field is hidden.
  expect(
    driveState({ credential_json: { google_service_account_key: "****" } })
      .credential_kind
  ).toBe("service_account");
});

test("a credential swap updates the credential kind", () => {
  expect(
    driveState({ credential_json: { google_tokens: "****" } }).credential_kind
  ).toBe("oauth");
});

test("without a credential the kind is not sent", () => {
  expect(driveState(null)).not.toHaveProperty("credential_kind");
});
