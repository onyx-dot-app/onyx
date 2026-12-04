import { expect, type Locator, type Page } from "@playwright/test";
import { ADMIN_ROUTES } from "@/lib/admin-routes";

/**
 * The voice providers on AI Providers: the Voice group's cards for providers
 * not yet connected, and the connected ones under Available Providers.
 */
export class AdminVoiceProvidersPage {
  readonly page: Page;

  constructor(page: Page) {
    this.page = page;
  }

  async goto(): Promise<void> {
    await this.page.goto(ADMIN_ROUTES.AI_PROVIDERS.path);
    await this.page.waitForURL(`**${ADMIN_ROUTES.AI_PROVIDERS.path}**`);
    await expect(
      this.page.getByText("Voice", { exact: true }).first()
    ).toBeVisible();
  }

  /** A voice provider's card, connected or not, by product name. */
  providerCard(label: string): Locator {
    return this.page.getByLabel(`${label} voice provider`, { exact: true });
  }

  /** Zoom's "Add Provider" card in the Voice group. */
  get zoomAddCard(): Locator {
    return this.page.getByLabel("Add Zoom Zoom Scribe", { exact: true });
  }

  /** A connected Zoom provider saved as "Zoom Scribe". */
  get zoomConnectedCard(): Locator {
    return this.providerCard("Zoom Scribe");
  }

  get modal(): Locator {
    return this.page.getByRole("dialog");
  }

  get apiKeyInput(): Locator {
    return this.modal.getByLabel("API Key");
  }

  get apiSecretInput(): Locator {
    return this.modal.getByLabel("API Secret");
  }

  get languageSelect(): Locator {
    return this.modal.getByRole("combobox", { name: "Spoken Language" });
  }

  get connectButton(): Locator {
    return this.modal.getByRole("button", { name: "Connect" });
  }

  get updateButton(): Locator {
    return this.modal.getByRole("button", { name: "Update" });
  }

  async expectZoomCard(): Promise<void> {
    await expect(this.zoomAddCard).toBeVisible();
    await expect(this.zoomAddCard).toContainText("Zoom Scribe");
  }

  async openZoomSetupModal(): Promise<void> {
    await this.zoomAddCard.getByRole("button", { name: "Connect" }).click();
    await expect(this.modal).toBeVisible();
    await expect(this.modal).toContainText("Connect Zoom AI Services");
    await expect(
      this.modal.getByRole("button", { name: "Connect" })
    ).toBeVisible();
  }

  async openZoomEditModal(): Promise<void> {
    await this.zoomConnectedCard.hover();
    await this.zoomConnectedCard
      .getByRole("button", { name: "Edit Zoom Scribe" })
      .click();
    await expect(this.modal).toBeVisible();
    await expect(this.modal).toContainText("Connect Zoom AI Services");
    await expect(
      this.modal.getByRole("button", { name: "Update" })
    ).toBeVisible();
  }

  async expectZoomSetupFields(): Promise<void> {
    // Zoom Scribe is a speech-to-text model only.
    await expect(this.modal).toContainText("Speech to Text");
    await expect(this.modal).not.toContainText("Text to Speech");
    await expect(this.apiKeyInput).toBeVisible();
    await expect(this.apiSecretInput).toBeVisible();
    await expect(this.languageSelect).toBeVisible();
  }

  async expectLanguageValue(language: string): Promise<void> {
    await expect(this.languageSelect).toHaveValue(language);
  }

  async fillZoomCredentials(credentials: {
    apiKey: string;
    apiSecret: string;
  }): Promise<void> {
    await this.apiKeyInput.fill(credentials.apiKey);
    await this.apiSecretInput.fill(credentials.apiSecret);
  }

  async selectLanguage(language: string): Promise<void> {
    await this.languageSelect.click();
    await this.page.getByRole("option", { name: language }).click();
    await this.expectLanguageValue(language);
  }

  async connectZoom(): Promise<void> {
    await expect(this.connectButton).toBeEnabled();
    await this.connectButton.click();
  }

  async updateZoom(): Promise<void> {
    await expect(this.updateButton).toBeEnabled();
    await this.updateButton.click();
  }
}
