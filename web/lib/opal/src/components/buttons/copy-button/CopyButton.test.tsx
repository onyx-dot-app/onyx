import { render, screen, setupUser } from "@tests/setup/test-utils";
import { CopyButton } from "@opal/components/buttons/copy-button/components";

test("a rejected rich write copies the plain text from the same export", async () => {
  const user = setupUser();
  const richWrite = jest
    .spyOn(navigator.clipboard, "write")
    .mockRejectedValue(new Error("HTML unavailable"));
  const plainWrite = jest
    .spyOn(navigator.clipboard, "writeText")
    .mockResolvedValue(undefined);
  const item = Object.getOwnPropertyDescriptor(globalThis, "ClipboardItem");
  Object.defineProperty(globalThis, "ClipboardItem", {
    configurable: true,
    value: class {},
  });
  try {
    const getCopyContent = jest.fn(() => ({
      text: "a\tb",
      html: "<table></table>",
    }));
    render(<CopyButton getCopyContent={getCopyContent} />);
    await user.click(screen.getByRole("button", { name: "Copy" }));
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
