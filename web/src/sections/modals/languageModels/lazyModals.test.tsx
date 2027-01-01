import { render, screen, waitFor } from "@tests/setup/test-utils";
import { getModelIcon, getProvider } from "@/lib/languageModels/utils";
import { preloadProviderModals } from "@/sections/modals/languageModels/lazyModals";

const mockModalLoaded = jest.fn();
let mockDownloadFails = false;
const mockToastError = jest.fn();
jest.mock("@opal/layouts", () => ({
  ...jest.requireActual("@opal/layouts"),
  toast: { error: (...args: unknown[]) => mockToastError(...args) },
}));
jest.mock("@/sections/modals/languageModels/OpenAIModal", () => {
  if (mockDownloadFails) throw new Error("offline");
  mockModalLoaded();
  return { __esModule: true, default: () => <div>OpenAI setup</div> };
});

// Not the real chunk: Jest reads and compiles all of its modals in the first
// import, which can take longer than a query waits.
jest.mock("@/sections/modals/languageModels/providerModals", () => ({
  __esModule: true,
  OpenAIModal: jest.requireMock("@/sections/modals/languageModels/OpenAIModal")
    .default,
  AnthropicModal: () => <div>Anthropic setup</div>,
}));

// The tests run in this order: a module loads one time for the whole file.
test("the provider table and the model icons load no setup modal", () => {
  expect(getProvider("openai").companyName).toBe("OpenAI");
  expect(getModelIcon("openai", "gpt-6-sol")).toBe(getProvider("openai").icon);
  expect(mockModalLoaded).not.toHaveBeenCalled();
});

test("a failed download closes the modal with an error, and the next open tries again", async () => {
  mockDownloadFails = true;
  const onOpenChange = jest.fn();
  const { Modal } = getProvider("openai");
  render(<Modal onOpenChange={onOpenChange} />);
  await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  expect(mockToastError).toHaveBeenCalledWith(
    expect.stringContaining("offline")
  );
  mockDownloadFails = false;
});

test("a modal opened before the preload ends shows when it loads", async () => {
  preloadProviderModals();
  const { Modal } = getProvider("openai");
  render(<Modal />);
  expect(screen.queryByText("OpenAI setup")).not.toBeInTheDocument();
  expect(await screen.findByText("OpenAI setup")).toBeInTheDocument();
  expect(mockModalLoaded).toHaveBeenCalledTimes(1);
});

test("a loaded modal shows in the first render", () => {
  preloadProviderModals();
  const { Modal } = getProvider("anthropic");
  render(<Modal />);
  expect(screen.getByText("Anthropic setup")).toBeInTheDocument();
});
