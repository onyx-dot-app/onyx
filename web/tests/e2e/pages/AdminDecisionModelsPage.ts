import { expect, type Locator, type Page } from "@playwright/test";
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

  get modal(): Locator {
    return this.page.getByRole("dialog").last();
  }

  /** A model row's checkbox in the open modal, by the model's name. */
  modelCheckbox(modelName: string): Locator {
    return this.modal.getByRole("checkbox", { name: modelName, exact: true });
  }

  /** Opens the Decisions group's Zoom card: the Zoom AI Decisions provider,
   *  apart from Zoom Scribe's voice provider. */
  async openZoomSetup(): Promise<void> {
    await this.page
      .getByLabel("Add Zoom Zoom AI Decisions", { exact: true })
      .click();
    await expect(
      this.modal.getByText("Configure Zoom AI Decisions", { exact: true })
    ).toBeVisible();
    await expect(this.modal.getByLabel("API Key")).toBeVisible();
    await expect(this.modal.getByLabel("API Secret")).toBeVisible();
    await expect(this.modelCheckbox("Zoom Decisions")).toBeVisible();
    // Zoom Scribe is set up from the Voice group.
    await expect(this.modelCheckbox("Zoom Scribe Live")).toHaveCount(0);
  }

  async fillCredentials(apiKey: string, apiSecret: string): Promise<void> {
    await this.modal.getByLabel("API Key").fill(apiKey);
    await this.modal.getByLabel("API Secret").fill(apiSecret);
  }

  async connect(): Promise<void> {
    const connectButton = this.modal.getByRole("button", { name: "Connect" });
    await expect(connectButton).toBeEnabled();
    await connectButton.click();
  }
}
