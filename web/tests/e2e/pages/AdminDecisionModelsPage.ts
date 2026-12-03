import { expect, type Page } from "@playwright/test";
import { ADMIN_ROUTES } from "@/lib/admin-routes";

export class AdminDecisionModelsPage {
  constructor(readonly page: Page) {}

  /** Decision providers are set up on the AI Providers page. */
  async open(): Promise<void> {
    await this.page.goto(ADMIN_ROUTES.AI_PROVIDERS.path);
    await expect(
      this.page.getByLabel("admin-page-title").getByText("AI Providers")
    ).toBeVisible();
  }

  async openZoomSetup(): Promise<void> {
    // The Decisions card to connect Zoom, or its provider card once connected.
    await this.page
      .getByLabel(/^(Add Zoom Zoom AI Decisions|Zoom AI Decisions)$/)
      .first()
      .click();
    const dialog = this.page.getByRole("dialog");
    await expect(
      dialog.getByText("Connect Zoom AI Services", { exact: true })
    ).toBeVisible();
    await expect(dialog.getByLabel("API Key")).toBeVisible();
    await expect(dialog.getByLabel("API Secret")).toBeVisible();
    await expect(dialog).toContainText(
      "Use one connection for Zoom Scribe and Zoom AI Decisions. Changes apply to both."
    );
    await expect(
      dialog.getByRole("link", { name: "Set up Voice" })
    ).toHaveCount(0);
  }
}
