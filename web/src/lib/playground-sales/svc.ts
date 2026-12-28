import { errorHandlingFetchWith } from "@/lib/fetcher";
import type { SalesLeadKind, SalesSource } from "@/lib/playground-sales/types";

export interface SalesLeadRequest {
  kind: SalesLeadKind;
  message?: string;
  source: SalesSource;
}

/** Sends the admin's lead to the sales inbox. */
export async function sendSalesLead(lead: SalesLeadRequest): Promise<void> {
  await errorHandlingFetchWith<null>("/api/playground/trial/talk-to-sales", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(lead),
  });
}
