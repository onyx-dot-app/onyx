import { test } from "@tests/e2e/fixtures/base";
import { AdminDecisionModelsPage } from "@tests/e2e/pages/AdminDecisionModelsPage";

test("Zoom setup provides shared credentials directly on AI Providers", async ({
  page,
}) => {
  const decisionModels = new AdminDecisionModelsPage(page);
  await decisionModels.open();
  await decisionModels.openZoomSetup();
});
