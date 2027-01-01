import { render, screen, waitFor } from "@tests/setup/test-utils";
import { getProvider } from "@/lib/languageModels/utils";

let mockDownloadFails = true;
const mockToastError = jest.fn();
jest.mock("@opal/layouts", () => ({
  ...jest.requireActual("@opal/layouts"),
  toast: { error: (...args: unknown[]) => mockToastError(...args) },
}));
jest.mock("@/sections/modals/languageModels/providerModals", () => {
  if (mockDownloadFails) throw new Error("offline");
  return { __esModule: true, OpenAIModal: () => <div>OpenAI setup</div> };
});

// In its own file: the retry loads the modals for all later tests of a file.
test("a failed download closes the modal with an error, and the next open tries again", async () => {
  const onOpenChange = jest.fn();
  const { Modal } = getProvider("openai");
  const { unmount } = render(<Modal onOpenChange={onOpenChange} />);
  await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  expect(mockToastError).toHaveBeenCalledWith(
    expect.stringContaining("offline")
  );
  unmount();

  mockDownloadFails = false;
  render(<Modal onOpenChange={onOpenChange} />);
  expect(await screen.findByText("OpenAI setup")).toBeInTheDocument();
});
