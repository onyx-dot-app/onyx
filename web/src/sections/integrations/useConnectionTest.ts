import { useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "@opal/layouts";
import { testIntegrationConnection } from "@/lib/integrations/svc";

/** Runs a connection test and shows its result in a toast. `running` holds
 * the tested action key, `""` for the whole integration, or null. */
export default function useConnectionTest(integrationId: number) {
  const t = useTranslations("admin.integrations.detail");
  const [running, setRunning] = useState<string | null>(null);

  async function run(actionKey?: string): Promise<void> {
    setRunning(actionKey ?? "");
    try {
      const result = await testIntegrationConnection(integrationId, actionKey);
      const message = t("testResult", {
        outcome: result.outcome,
        count: result.action_count,
        status: result.status_code ?? "none",
      });
      if (result.outcome === "passed") toast.success(message);
      else toast.error(message, { description: result.detail ?? undefined });
    } catch (testError) {
      toast.error(
        testError instanceof Error ? testError.message : t("loadFailed")
      );
    } finally {
      setRunning(null);
    }
  }

  return { running, run };
}
