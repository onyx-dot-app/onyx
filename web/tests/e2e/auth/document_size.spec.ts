import { expect } from "@playwright/test";
import { test } from "@tests/e2e/fixtures/base";
import english from "@/i18n/messages/en.json";

test("the document links the UI text and does not hold it", async ({
  request,
}) => {
  const response = await request.get("/auth/login");
  const html = await response.text();

  const head = html.slice(0, html.indexOf("</head>"));
  expect(head).toContain('href="/_next/static/media/en.');
  // Text of the admin panel, which the login page never shows.
  expect(html).not.toContain(english.admin.billing.downgrade.modal.title);
});
