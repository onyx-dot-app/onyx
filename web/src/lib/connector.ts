import { fetchErrorWithDetail } from "@/lib/fetcher";
import type {
  Connector,
  ConnectorBase,
  ConnectorSnapshot,
} from "@/lib/connectors/types";
async function handleResponse(
  response: Response
): Promise<[string | null, any]> {
  const responseJson = await response.json();
  if (response.ok) {
    return [null, responseJson];
  }
  return [responseJson.detail, null];
}

export async function fetchConnectors(
  credential_id: number
): Promise<ConnectorSnapshot[]> {
  const url = `/api/manage/admin/connector?credential=${credential_id}`;
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`Failed to fetch connectors: ${await response.text()}`);
  }
  const connectors: ConnectorSnapshot[] = await response.json();
  return connectors;
}

/** Creates a connector. A refused create throws a `FetchError` whose message
 * is the server's reason. */
export async function createConnector<T>(
  connector: ConnectorBase<T>
): Promise<Connector<T>> {
  const response = await fetch(`/api/manage/admin/connector`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(connector),
  });
  if (!response.ok) {
    throw await fetchErrorWithDetail(
      response,
      `Unable to create connector (${response.status})`
    );
  }
  return response.json();
}

export async function updateConnectorCredentialPairName(
  ccPairId: number,
  newName: string
): Promise<Response> {
  return fetch(
    `/api/manage/admin/cc-pair/${ccPairId}/name?new_name=${encodeURIComponent(
      newName
    )}`,
    {
      method: "PUT",
      headers: {
        "Content-Type": "application/json",
      },
    }
  );
}

export async function updateConnectorCredentialPairProperty(
  ccPairId: number,
  name: string,
  value: string
): Promise<Response> {
  return fetch(`/api/manage/admin/cc-pair/${ccPairId}/property`, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      name: name,
      value: value,
    }),
  });
}

export async function updateConnector<T>(
  connector: Connector<T>
): Promise<Connector<T>> {
  const response = await fetch(`/api/manage/admin/connector/${connector.id}`, {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(connector),
  });
  return await response.json();
}

export async function runConnector(
  connectorId: number,
  credentialIds: number[],
  fromBeginning: boolean = false
): Promise<string | null> {
  const response = await fetch("/api/manage/admin/connector/run-once", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      connector_id: connectorId,
      credentialIds,
      from_beginning: fromBeginning,
    }),
  });
  if (!response.ok) {
    return (await response.json()).detail;
  }
  return null;
}
