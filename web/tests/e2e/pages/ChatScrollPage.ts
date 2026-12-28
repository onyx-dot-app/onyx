import { execFileSync } from "node:child_process";
import { expect, type Page } from "@tests/e2e/fixtures/base";

// Mount the production component with a fixed viewport. The test controls
// each chunk of the reply independently of model and network timing.
function buildFixture() {
  return execFileSync(
    "bun",
    [
      "build",
      "tests/e2e/chat/scrollFixture.tsx",
      "--loader",
      ".css:text",
      "--production",
    ],
    { encoding: "utf8" }
  );
}

export class ChatScrollPage {
  constructor(private readonly page: Page) {}

  private get view() {
    return this.page.getByTestId("chat-scroll-container");
  }

  async open() {
    await this.page.clock.install();
    await this.page.setContent(
      "<style>[data-chat-scroll]{height:400px;overflow:auto}</style><body></body>"
    );
    await this.page.addScriptTag({ content: buildFixture() });
    await this.expectPosition(600);
    await this.view.evaluate((view) => {
      view.addEventListener("scroll", () => {
        view.dataset.scrolledTo = String(view.scrollTop);
      });
    });
    await this.view.hover();
  }

  async wheel(delta: number, top: number) {
    await this.page.mouse.wheel(0, delta);
    // WebKit can expose the new scrollTop before dispatching scroll.
    await expect(this.view).toHaveAttribute("data-scrolled-to", String(top));
  }

  async resizeReply(height: number) {
    await this.view.locator("#message-1").evaluate((row, height) => {
      row.style.height = height + "px";
      row.appendChild(document.createElement("span"));
    }, height);
    await expect(this.view).toHaveJSProperty("scrollHeight", height);
    // Advance pending input, animation and resize work past settlement.
    await this.page.clock.runFor(1000);
  }

  async expectPosition(top: number) {
    await expect(this.view).toHaveJSProperty("scrollTop", top);
  }

  async switchChat() {
    await this.page.getByRole("button", { name: "Switch" }).click();
  }

  async startJump() {
    await this.page.clock.pauseAt(new Date(Date.now() + 1000));
    await this.jump();
    await this.page.clock.runFor(80);
    await expect
      .poll(() =>
        this.view.evaluate(
          ({ scrollTop }) => scrollTop > 100 && scrollTop < 600
        )
      )
      .toBe(true);
  }

  async focusFirstAction() {
    const action = this.view.getByRole("button", { name: "First action" });
    await action.focus();
    await this.page.clock.runFor(1000);
    await expect(action).toBeFocused();
    await expect(action).toBeInViewport();
  }

  async interruptJump() {
    await this.startJump();
    const top = await this.view.evaluate((view) => view.scrollTop);
    await this.view.hover();
    await this.wheel(-12, top - 12);
    return top - 12;
  }

  async jump() {
    await this.page.getByRole("button", { name: "Jump" }).click();
  }
}
