import { type Locator, expect } from "@playwright/test";

/** The "Capabilities" region of an MCP integration: the counts, the
 * protocol version, the chat hint, and the resource, template and prompt
 * rows. The admin tab and the member panel show the same region. */
export class McpCapabilitiesPanel {
  readonly region: Locator;

  constructor(scope: Locator) {
    this.region = scope.getByRole("region", {
      name: "Capabilities",
      exact: true,
    });
  }

  /** A count badge such as "1 resource". */
  badge(text: string | RegExp): Locator {
    return this.region.getByText(text, { exact: true });
  }

  protocolBadge(): Locator {
    return this.region.getByText(/^MCP \d{4}-\d{2}-\d{2}$/);
  }

  toolCountBadge(): Locator {
    return this.region.getByText(/^\d+ tools?$/);
  }

  /** A row's title, URI or argument list. */
  item(text: string): Locator {
    return this.region.getByText(text, { exact: true });
  }

  /** The hint that names the chat entry point of the server. */
  chatHint(server: string): Locator {
    return this.region.getByText(
      `click the paperclip, then Add from ${server}`,
      { exact: false }
    );
  }

  async expectVisible(...locators: Locator[]): Promise<void> {
    for (const locator of locators) await expect(locator).toBeVisible();
  }
}
