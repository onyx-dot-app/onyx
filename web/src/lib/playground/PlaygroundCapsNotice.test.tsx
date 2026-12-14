import { render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { ValidSources } from "@/lib/connectors/types/source";
import PlaygroundCapsNotice from "@/lib/playground/PlaygroundCapsNotice";
import type { SalesHandoff } from "@/lib/playground-sales/types";
import {
  ASK_ADMIN_HANDOFF,
  NO_HANDOFF,
  panelHandoff,
} from "@tests/setup/salesHandoffTestUtils";

const mockOpenPanel = jest.fn();
let mockHandoff: SalesHandoff = NO_HANDOFF;
jest.mock("@/lib/playground-sales/hooks", () => ({
  useSalesHandoff: () => mockHandoff,
}));

// The notice renders as Opal markdown. Under Jest, react-markdown's default
// export loads as a module object, so render the source text as is.
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));

beforeEach(() => {
  mockHandoff = panelHandoff(mockOpenPanel);
});

describe("playground caps notice", () => {
  test("gives an admin what is used of the connector cap and the panel", async () => {
    render(
      <PlaygroundCapsNotice caps={{ connectors: { used: 2, limit: 5 } }} />
    );
    expect(screen.getByText("Playground Limits")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Connectors: 2 of 5 connectors set up. Your own Onyx has no such limit."
      )
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Talk to sales" })
    );
    expect(mockOpenPanel).toHaveBeenCalled();
  });

  test("sends a connector manager who is not an admin to their admin", () => {
    mockHandoff = ASK_ADMIN_HANDOFF;
    render(
      <PlaygroundCapsNotice caps={{ connectors: { used: 2, limit: 5 } }} />
    );
    expect(
      screen.getByText(/no such limit\. Contact your admin\.$/)
    ).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  test("says when the cap is reached", () => {
    render(
      <PlaygroundCapsNotice caps={{ connectors: { used: 5, limit: 5 } }} />
    );
    expect(
      screen.getByText(/reached the playground's limit of 5 connectors/)
    ).toBeInTheDocument();
  });

  test("adds the sitemap limit on the web connector form", () => {
    render(
      <PlaygroundCapsNotice
        caps={{ connectors: { used: 2, limit: 5 }, sitemap_pages: 200 }}
        source={ValidSources.Web}
      />
    );
    expect(
      screen.getByText(/sitemap may list up to 200 pages/)
    ).toBeInTheDocument();
  });

  test("leaves the sitemap limit off other sources", () => {
    render(
      <PlaygroundCapsNotice
        caps={{ connectors: { used: 2, limit: 5 }, sitemap_pages: 200 }}
        source={ValidSources.Slack}
      />
    );
    expect(screen.getByText(/2 of 5 connectors/)).toBeInTheDocument();
    expect(screen.queryByText(/200 pages/)).not.toBeInTheDocument();
  });

  test("shows the sitemap limit when the connector cap is lifted", () => {
    render(
      <PlaygroundCapsNotice
        caps={{ sitemap_pages: 200 }}
        source={ValidSources.Web}
      />
    );
    expect(
      screen.getByText(/sitemap may list up to 200 pages/)
    ).toBeInTheDocument();
  });

  test("adds the file size limit on the File connector form", () => {
    render(
      <PlaygroundCapsNotice
        caps={{ connectors: { used: 2, limit: 5 }, connector_file_mb: 100 }}
        source={ValidSources.File}
      />
    );
    expect(screen.getByText(/2 of 5 connectors/)).toBeInTheDocument();
    expect(
      screen.getByText(/each uploaded file may be up to 100 MB/)
    ).toBeInTheDocument();
  });

  test("shows the file size limit alone while a File connector is edited", () => {
    render(
      <PlaygroundCapsNotice
        caps={{ connector_file_mb: 100 }}
        source={ValidSources.File}
      />
    );
    expect(
      screen.getByText(/each uploaded file may be up to 100 MB/)
    ).toBeInTheDocument();
    expect(screen.queryByText(/connectors/)).not.toBeInTheDocument();
  });

  test("shows the integration caps with one sales button", () => {
    render(
      <PlaygroundCapsNotice
        caps={{
          connectors: { used: 1, limit: 5 },
          mcp_servers: { used: 2, limit: 5 },
          custom_apis: { used: 5, limit: 5 },
        }}
        kind="integrations"
      />
    );
    expect(screen.getByText(/MCP servers: 2 of 5 added/)).toBeInTheDocument();
    expect(
      screen.getByText(/Custom APIs \(OpenAPI or GraphQL\): 5 of 5 added/)
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole("button", { name: "Talk to sales" })
    ).toHaveLength(1);
    expect(
      screen.getByText(/Your own Onyx has no such limits\.$/)
    ).toBeInTheDocument();
    expect(screen.queryByText(/connectors set up/)).not.toBeInTheDocument();
  });

  test("a connector page leaves out the integration caps", () => {
    render(
      <PlaygroundCapsNotice
        caps={{
          connectors: { used: 1, limit: 5 },
          mcp_servers: { used: 2, limit: 5 },
        }}
      />
    );
    expect(screen.getByText(/1 of 5 connectors/)).toBeInTheDocument();
    expect(screen.queryByText(/MCP servers/)).not.toBeInTheDocument();
  });

  test("renders nothing off the playground", () => {
    const { container } = render(<PlaygroundCapsNotice caps={{}} />);
    expect(container).toBeEmptyDOMElement();
  });
});
