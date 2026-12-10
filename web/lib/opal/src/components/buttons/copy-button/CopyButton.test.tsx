import { render, screen, setupUser } from "@tests/setup/test-utils";
import { CopyButton } from "@opal/components/buttons/copy-button/components";

test("copy offers HTML first and uses the same export for a plain-text fallback", async () => {
  const user = setupUser();
  const richWrite = jest
    .spyOn(navigator.clipboard, "write")
    .mockRejectedValue(new Error("HTML unavailable"));
  const plainWrite = jest
    .spyOn(navigator.clipboard, "writeText")
    .mockResolvedValue(undefined);
  const item = Object.getOwnPropertyDescriptor(globalThis, "ClipboardItem");
  const clipboardItem = jest.fn((_formats: Record<string, Blob>) => ({}));
  Object.defineProperty(globalThis, "ClipboardItem", {
    configurable: true,
    value: clipboardItem,
  });
  try {
    const getCopyContent = jest.fn(() => ({
      text: "a\tb",
      html: "<table></table>",
    }));
    render(<CopyButton getCopyContent={getCopyContent} />);
    await user.click(screen.getByRole("button", { name: "Copy" }));
    expect(Object.keys(clipboardItem.mock.calls[0]?.[0] ?? {})).toEqual([
      "text/html",
      "text/plain",
    ]);
    expect(richWrite).toHaveBeenCalledTimes(1);
    expect(plainWrite).toHaveBeenCalledWith("a\tb");
    expect(getCopyContent).toHaveBeenCalledTimes(1);
  } finally {
    richWrite.mockRestore();
    plainWrite.mockRestore();
    if (item) Object.defineProperty(globalThis, "ClipboardItem", item);
    else Reflect.deleteProperty(globalThis, "ClipboardItem");
  }
});
