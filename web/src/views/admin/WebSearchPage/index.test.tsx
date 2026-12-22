import { render, screen, within } from "@tests/setup/test-utils";
import WebSearchPage from "@/views/admin/WebSearchPage";
import { useWebSearchProviders } from "@/lib/webSearch/hooks";

jest.mock("@/lib/webSearch/hooks", () => ({
  useWebSearchProviders: jest.fn(),
}));

const mockUseWebSearchProviders = useWebSearchProviders as jest.Mock;

describe("WebSearchPage", () => {
  it("asks to connect the TinyFish crawler when only the search side has a key", async () => {
    mockUseWebSearchProviders.mockReturnValue({
      searchProviders: [
        {
          id: 1,
          name: "TinyFish",
          provider_type: "tinyfish",
          is_active: true,
          config: null,
          masked_api_key: "abcd****wxyz",
        },
      ],
      contentProviders: [],
      isLoading: false,
      mutateSearchProviders: jest.fn(),
      mutateContentProviders: jest.fn(),
    });

    render(<WebSearchPage />);

    const crawlers = within(await screen.findByTestId("content-provider-list"));
    const card = crawlers.getByLabelText("TinyFish");
    expect(
      within(card).getByRole("button", { name: "Connect" })
    ).toBeInTheDocument();
  });
});
