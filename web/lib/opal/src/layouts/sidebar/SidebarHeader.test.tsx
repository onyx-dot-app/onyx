import { render, screen, userEvent } from "@tests/setup/test-utils";
import { SidebarLayouts, SidebarStateProvider } from "@opal/layouts";

jest.mock("@opal/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: false, isSmallScreen: false }),
}));

interface RailedHeaderProps {
  home?: {
    link: {
      href: string;
      onClick: (event: React.MouseEvent<HTMLElement>) => void;
    };
    label: string;
  };
}

function RailedHeader({ home }: RailedHeaderProps) {
  return (
    <SidebarStateProvider>
      <SidebarLayouts.Root rail={<SidebarLayouts.Rail />}>
        <SidebarLayouts.Header
          logo={<span>Mark</span>}
          wordmark={<span>Onyx</span>}
          home={home}
        />
      </SidebarLayouts.Root>
    </SidebarStateProvider>
  );
}

test("under a rail, the brand row links to the given home", async () => {
  // A client-side navigation, as `linkTo` makes: it handles the click itself.
  const onClick = jest.fn((event: React.MouseEvent<HTMLElement>) =>
    event.preventDefault()
  );
  render(
    <RailedHeader
      home={{ link: { href: "/app/customize", onClick }, label: "Home" }}
    />
  );
  const link = screen.getByRole("link", { name: "Home" });
  expect(link).toHaveAttribute("href", "/app/customize");
  expect(link).toHaveTextContent("MarkOnyx");
  await userEvent.click(link);
  expect(onClick).toHaveBeenCalledTimes(1);
});

test("without a home, the brand row is not a link", () => {
  render(<RailedHeader />);
  expect(screen.getByText("Onyx")).toBeInTheDocument();
  expect(screen.queryByRole("link")).toBeNull();
});
