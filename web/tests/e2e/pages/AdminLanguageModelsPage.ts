/**
 * Page Object Model for the AI admin pages: provider cards on AI Providers
 * (/admin/ai-providers) and the Cost Overrides panel on Default Models
 * (/admin/default-models).
 *
 * Provider and override cards are labelled with their bare names (a
 * provider's name, an override's model display name). An override card's
 * description also shows its provider's name, so text locators would match
 * both cards; these locate by exact label instead.
 */

import type { Locator, Page } from "@playwright/test";
import { ADMIN_ROUTES } from "@/lib/admin-routes";

export class AdminLanguageModelsPage {
  readonly page: Page;
  readonly costOverridesLoadError: Locator;

  constructor(page: Page) {
    this.page = page;
    this.costOverridesLoadError = page.getByText(
      "Failed to load cost overrides."
    );
  }

  async gotoAiProviders(): Promise<void> {
    await this.page.goto(ADMIN_ROUTES.AI_PROVIDERS.path);
  }

  async gotoDefaultModels(): Promise<void> {
    await this.page.goto(ADMIN_ROUTES.LLM_MODELS.path);
  }

  /** A Default Models select, by its row title. */
  defaultModelSelect(title: string): Locator {
    return this.page.getByRole("combobox", { name: title });
  }

  /** Picks an option in a Default Models select. It searches for the
   *  option first: a provider group without the selection starts folded. */
  async pickDefaultModel(title: string, option: string): Promise<void> {
    await this.defaultModelSelect(title).click();
    await this.page
      .getByRole("searchbox", { name: "Search", exact: true })
      .fill(option);
    await this.page.getByRole("option", { name: option }).click();
  }

  /** The configured provider's card. */
  providerCard(providerName: string): Locator {
    return this.page.getByLabel(providerName, { exact: true });
  }

  /** A cost override's card, by its model display name. */
  costOverrideCard(modelDisplayName: string): Locator {
    return this.page.getByLabel(modelDisplayName, { exact: true });
  }
}
