import { expect, type Locator, type Page } from "@playwright/test";
import { ADMIN_ROUTES } from "@/lib/admin-routes";

/**
 * Voice on AI Providers: the Voice group's cards, which open the same
 * provider modals as the other groups, and connected providers under
 * Available Providers.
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
      this.page.getByText("Add Provider", { exact: true }).first()
    ).toBeVisible();
  }

  /** An Add Provider card, by company and product name. */
  addCard(company: string, product: string): Locator {
    return this.page.getByLabel(`Add ${company} ${product}`, { exact: true });
  }

  /** A connected provider's card, by its name. */
  providerCard(name: string): Locator {
    return this.page.getByLabel(name, { exact: true });
  }

  get modal(): Locator {
    return this.page.getByRole("dialog").last();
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

  /** A model row's checkbox in the open modal, by the model's name. */
  modelCheckbox(modelName: string): Locator {
    return this.modal.getByRole("checkbox", { name: modelName, exact: true });
  }

  async openAddModal(company: string, product: string): Promise<void> {
    await this.addCard(company, product)
      .getByRole("button", { name: "Connect" })
      .click();
    await expect(this.modal).toBeVisible();
    await expect(this.connectButton).toBeVisible();
  }

  async openEditModal(name: string): Promise<void> {
    const card = this.providerCard(name);
    await card.hover();
    await card.getByRole("button", { name: `Edit ${name}` }).click();
    await expect(this.modal).toBeVisible();
    await expect(this.updateButton).toBeVisible();
  }

  async expectZoomFields(): Promise<void> {
    await expect(this.apiKeyInput).toBeVisible();
    await expect(this.apiSecretInput).toBeVisible();
    await expect(this.modelCheckbox("Zoom Scribe Live")).toBeVisible();
    await expect(this.languageSelect).toBeVisible();
    // Zoom Scribe is speech to text only, so there is no voice to pick.
    await expect(this.modal.getByText("Voice", { exact: true })).toHaveCount(0);
  }

  async expectLanguageValue(language: string): Promise<void> {
    await expect(this.languageSelect).toHaveValue(language);
  }

  async fillCredentials(credentials: {
    apiKey: string;
    apiSecret?: string;
  }): Promise<void> {
    await this.apiKeyInput.fill(credentials.apiKey);
    if (credentials.apiSecret !== undefined) {
      await this.apiSecretInput.fill(credentials.apiSecret);
    }
  }

  async selectLanguage(language: string): Promise<void> {
    await this.languageSelect.click();
    await this.page.getByRole("option", { name: language }).click();
    await this.expectLanguageValue(language);
  }

  async connect(): Promise<void> {
    await expect(this.connectButton).toBeEnabled();
    await this.connectButton.click();
  }

  async update(): Promise<void> {
    await expect(this.updateButton).toBeEnabled();
    await this.updateButton.click();
  }
}
