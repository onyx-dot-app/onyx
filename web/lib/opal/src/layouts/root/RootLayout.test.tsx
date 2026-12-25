import { render } from "@testing-library/react";
import { RootLayout } from "@opal/layouts";

function documentIsLocked(): boolean {
  return document.documentElement.hasAttribute("data-opal-root-layout");
}

it("locks the document only while the frame is mounted", () => {
  const { rerender } = render(<p>Log in</p>);
  expect(documentIsLocked()).toBe(false);

  rerender(<RootLayout.Root key="app">App</RootLayout.Root>);
  expect(documentIsLocked()).toBe(true);

  rerender(<RootLayout.Root key="admin">Admin</RootLayout.Root>);
  expect(documentIsLocked()).toBe(true);

  rerender(<p>Log in</p>);
  expect(documentIsLocked()).toBe(false);
});
