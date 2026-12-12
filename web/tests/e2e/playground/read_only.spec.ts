import { execFileSync } from "node:child_process";
import { expect, test } from "@tests/e2e/fixtures/base";
import { ReadOnlyPage } from "@tests/e2e/pages/ReadOnlyPage";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { signInAsPlaygroundCreator } from "@tests/e2e/utils/playground";

// The control plane sets the status; a test deployment needs a command that
// does the same, called as `<command> <email> <read_only|active>`.
const STATUS_COMMAND = process.env.PLAYGROUND_E2E_STATUS_CMD;
const STATUS_COMMAND_TIMEOUT_MS = 30_000;

function setStatus(email: string, status: "read_only" | "active"): void {
  execFileSync(STATUS_COMMAND ?? "", [email, status], {
    timeout: STATUS_COMMAND_TIMEOUT_MS,
  });
}

test.describe("Playground read-only week @playground", () => {
  test.skip(
    process.env.PLAYGROUND_E2E !== "1" || !STATUS_COMMAND,
    "Set PLAYGROUND_E2E=1 and PLAYGROUND_E2E_STATUS_CMD against a playground deployment."
  );

  test("reads work, changes are refused, and active again restores them", async ({
    page,
  }) => {
    const { email } = await signInAsPlaygroundCreator(page);
    const readOnly = new ReadOnlyPage(page);
    setStatus(email, "read_only");

    await readOnly.goto();
    await readOnly.dismissExplainer();
    await expect(readOnly.card).toContainText(
      "until your workspace is deleted"
    );
    await expect(readOnly.composer).toHaveAttribute(
      "data-placeholder",
      "Read-only"
    );
    expect(
      (await page.request.get("/api/chat/get-user-chat-sessions")).ok()
    ).toBe(true);
    const refused = await page.request.post("/api/chat/create-chat-session", {
      data: { persona_id: 0, description: "read-only e2e" },
    });
    expect(refused.status()).toBe(403);
    expect((await refused.json()).error_code).toBe("TRIAL_READ_ONLY");

    await readOnly.goto();
    await expect(readOnly.card).toBeVisible();
    await expect(readOnly.explainer).toBeHidden();

    setStatus(email, "active");
    await expect(
      new OnyxApiClient(page.request).createChatSession("active again")
    ).resolves.toBeTruthy();
    await readOnly.goto();
    await expect(readOnly.card).toBeHidden();
    await expect(readOnly.composer).not.toHaveAttribute(
      "data-placeholder",
      "Read-only"
    );
  });
});
