import { type Locator, type Page, expect } from "@playwright/test";

/**
 * The approval requests of a chat. A request that waits for a decision shows
 * in the requests dock above the input bar, one at a time. The transcript
 * shows no card: the step of the call says what it waits for, and later how
 * it ended.
 */
export class ToolApprovalCard {
  readonly page: Page;
  /** Every approval card on the page; only the dock shows them. */
  readonly cards: Locator;
  readonly dock: Locator;
  /** The card that the dock shows. */
  readonly card: Locator;
  readonly transcript: Locator;
  readonly approveButton: Locator;

  constructor(page: Page) {
    this.page = page;
    this.cards = page.getByTestId("tool-approval-card");
    this.dock = page.getByTestId("tool-requests-dock");
    this.card = this.dock.getByTestId("tool-approval-card");
    this.transcript = page.getByTestId("chat-scroll-container");
    this.approveButton = this.card.getByRole("button", {
      name: "Approve this action once",
      exact: true,
    });
  }

  /** `headline` is the visible header: "{action} in {integration}". A
   * command's request adds its deadline. The transcript shows no card. */
  async expectPending(headline: string): Promise<void> {
    const name = headline.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    await expect(
      this.card.getByRole("button", {
        name: new RegExp(`^Approval requested: ${name}(\\.? ?Approve by .+)?$`),
      })
    ).toBeVisible({ timeout: 30_000 });
    await expect(this.transcript.getByTestId("tool-approval-card")).toHaveCount(
      0
    );
  }

  /** The input bar does not cover the waiting card. */
  async expectPendingInView(): Promise<void> {
    await expect(this.card).toBeInViewport();
  }

  async expectArgument(value: string, timeout?: number): Promise<void> {
    await expect(this.card.getByText(value, { exact: true })).toBeVisible({
      timeout,
    });
  }

  /** The waiting card names the agent that asks. */
  async expectAgentRequest(agent: string, toolName: string): Promise<void> {
    const escape = (value: string) =>
      value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    await expect(
      this.card.getByText(
        new RegExp(
          `^${escape(agent)} wants to run ${escape(toolName)}( in .+)?$`
        )
      )
    ).toBeVisible();
  }

  /** The dock's position, such as "1 of 2", for more than one request. */
  async expectPosition(
    current: number,
    total: number,
    timeout?: number
  ): Promise<void> {
    await expect(
      this.dock.getByText(`${current} of ${total}`, { exact: true })
    ).toBeVisible({ timeout });
  }

  /** The dock holds `total` requests, whichever one it shows. */
  async expectCount(total: number): Promise<void> {
    await expect(
      this.dock.getByText(new RegExp(`^\\d+ of ${total}$`))
    ).toBeVisible();
  }

  /** With two requests, shows the one that the dock does not show. */
  async showOther(): Promise<void> {
    const previous = this.dock.getByRole("button", {
      name: "Previous request",
      exact: true,
    });
    if (await previous.isEnabled()) await previous.click();
    else await this.next();
  }

  async next(): Promise<void> {
    await this.dock
      .getByRole("button", { name: "Next request", exact: true })
      .click();
  }

  async previous(): Promise<void> {
    await this.dock
      .getByRole("button", { name: "Previous request", exact: true })
      .click();
  }

  async approve(): Promise<void> {
    await this.approveButton.click();
  }

  async approveForChat(): Promise<void> {
    await this.card
      .getByRole("button", {
        name: "Approve now and run this tool without asking again for the rest of this chat",
        exact: true,
      })
      .click();
  }

  async reject(): Promise<void> {
    await this.card
      .getByRole("button", { name: "Reject this action", exact: true })
      .click();
  }

  /** A blocked send warns and brings the waiting card into view. */
  async expectSendBlocked(): Promise<void> {
    await expect(
      this.page.getByText("Approve or reject the pending tool calls first.", {
        exact: true,
      })
    ).toBeVisible();
    await this.expectPendingInView();
  }

  /** The step of the call in the reply shows `note`, such as "Waiting for
   * your approval" or "Not run: rejected". */
  async expectStepNote(note: string, timeout = 30_000): Promise<void> {
    await expect(
      this.transcript.getByText(note, { exact: true }).first()
    ).toBeVisible({ timeout });
  }

  /** A reader of the shared chat sees that the call waits for the owner,
   *  and gets no card to decide it. */
  async expectOwnerWaits(): Promise<void> {
    await expect(
      this.page
        .getByText("Waiting for the owner's approval", { exact: true })
        .first()
    ).toBeVisible({ timeout: 30_000 });
    await expect(this.cards).toHaveCount(0);
  }

  /** The step of the call that started a background agent shows no wait of
   *  the agent's request. */
  async expectNoStepWaits(): Promise<void> {
    await expect(
      this.transcript.getByText("Waiting for your approval", { exact: true })
    ).toHaveCount(0);
  }

  /** Nothing waits, and the reply keeps no card and no record of the
   * decision: the approved call's step shows as any other step. */
  async expectApproved(timeout = 30_000): Promise<void> {
    await expect(this.dock).toHaveCount(0, { timeout });
    await expect(
      this.transcript.getByText("Waiting for your approval", { exact: true })
    ).toHaveCount(0);
    await expect(this.transcript.getByText(/^Not run: /)).toHaveCount(0);
    await expect(this.transcript.getByTestId("tool-approval-card")).toHaveCount(
      0
    );
    await expect(this.transcript.getByText(/^Approved/)).toHaveCount(0);
  }

  /** The call did not run: its step says so, and nothing waits. */
  async expectNotRun(timeout = 30_000): Promise<void> {
    await this.expectStepNote("Not run: rejected", timeout);
    await expect(this.dock).toHaveCount(0);
    await expect(this.transcript.getByTestId("tool-approval-card")).toHaveCount(
      0
    );
  }
}
