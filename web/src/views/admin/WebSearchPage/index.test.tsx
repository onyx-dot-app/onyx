import { render, screen } from "@tests/setup/test-utils";
import WebSearchPage from "@/views/admin/WebSearchPage";
import { useWebSearchProviders } from "@/lib/webSearch/hooks";
import type {
  WebSearchProviderType,
  WebSearchProviderView,
} from "@/lib/webSearch/types";

jest.mock("@/lib/webSearch/hooks", () => ({
  useWebSearchProviders: jest.fn(),
}));

const SHUTDOWN_NOTICE = "Google PSE stops working on January 1, 2027";

function searchProvider(
  providerType: WebSearchProviderType,
  name: string
): WebSearchProviderView {
  return {
    id: 1,
    name,
    provider_type: providerType,
    is_active: true,
    config: { search_engine_id: "test-cx" },
    masked_api_key: "abcd...efgh",
  };
}

function renderPage(searchProviders: WebSearchProviderView[]) {
  jest.mocked(useWebSearchProviders).mockReturnValue({
    searchProviders,
    contentProviders: [],
    searchProvidersError: undefined,
    contentProvidersError: undefined,
    isLoading: false,
    mutateSearchProviders: jest.fn(),
    mutateContentProviders: jest.fn(),
  });
  render(<WebSearchPage />);
}

test("a workspace without Google PSE cannot set it up", () => {
  renderPage([searchProvider("serper", "Serper")]);

  expect(screen.getByLabelText("Serper")).toBeInTheDocument();
  expect(screen.queryByLabelText("Google PSE")).not.toBeInTheDocument();
  expect(screen.queryByText(SHUTDOWN_NOTICE)).not.toBeInTheDocument();
});

test("a Google PSE entry without credentials cannot be connected", () => {
  renderPage([
    {
      ...searchProvider("google_pse", "Google PSE"),
      is_active: false,
      masked_api_key: null,
    },
  ]);

  expect(screen.queryByLabelText("Google PSE")).not.toBeInTheDocument();
  expect(screen.queryByText(SHUTDOWN_NOTICE)).not.toBeInTheDocument();
});

test("a workspace with Google PSE keeps its card and sees the shutdown notice", () => {
  renderPage([searchProvider("google_pse", "Google PSE")]);

  expect(screen.getByLabelText("Google PSE")).toBeInTheDocument();
  expect(screen.getByText(SHUTDOWN_NOTICE)).toBeInTheDocument();
});

test.each([
  ["before", 1, 2],
  ["after", 2, 1],
])(
  "an entry without credentials %s the configured one hides nothing",
  (_position, emptyId, configuredId) => {
    renderPage(
      [
        {
          ...searchProvider("google_pse", "Old"),
          id: emptyId,
          masked_api_key: null,
        },
        { ...searchProvider("google_pse", "Google PSE"), id: configuredId },
      ].sort((a, b) => a.id - b.id)
    );

    expect(screen.getByLabelText("Google PSE")).toBeInTheDocument();
    expect(screen.getByText(SHUTDOWN_NOTICE)).toBeInTheDocument();
  }
);
