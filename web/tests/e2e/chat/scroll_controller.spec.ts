import { test } from "@tests/e2e/fixtures/base";
import { ChatScrollPage } from "@tests/e2e/pages/ChatScrollPage";

test("one wheel step pauses streaming until the user returns to the end", async ({
  page,
}) => {
  const chat = new ChatScrollPage(page);
  await chat.open();
  await chat.wheel(-12, 588);
  await chat.resizeReply(1048);
  await chat.expectPosition(588);
  await chat.wheel(60, 648);
  await chat.resizeReply(1100);
  await chat.expectPosition(700);
});

test("a collapse that clamps the reader to the end does not resume following", async ({
  page,
}) => {
  const chat = new ChatScrollPage(page);
  await chat.open();
  await chat.wheel(-100, 500);
  await chat.resizeReply(850);
  await chat.expectPosition(450);
  await chat.resizeReply(1000);
  await chat.expectPosition(450);
  await chat.jump();
  await chat.expectPosition(600);
});

test("restoring a chat just above the end keeps the saved reading position", async ({
  page,
}) => {
  const chat = new ChatScrollPage(page);
  await chat.open();
  await chat.wheel(-8, 592);
  await chat.resizeReply(1000);
  await chat.switchChat();
  await chat.expectPosition(600);
  await chat.switchChat();
  await chat.expectPosition(592);
  await chat.resizeReply(1048);
  await chat.expectPosition(592);
});

test.describe("animated scrolling", () => {
  test.use({ reducedMotion: "no-preference" });
  test("wheel input cancels an in-flight jump and its completion", async ({
    page,
  }) => {
    const chat = new ChatScrollPage(page);
    await chat.open();
    await chat.wheel(-500, 100);
    const position = await chat.interruptJump();
    await chat.resizeReply(1100);
    await chat.expectPosition(position);
  });
  test("moving focus during a jump keeps the focused control visible", async ({
    page,
  }) => {
    const chat = new ChatScrollPage(page);
    await chat.open();
    await chat.wheel(-500, 100);
    await chat.startJump();
    await chat.focusFirstAction();
  });
});
