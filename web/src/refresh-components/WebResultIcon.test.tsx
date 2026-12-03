import { fireEvent, render } from "@tests/setup/test-utils";
import { WebResultIcon } from "@/refresh-components/WebResultIcon";

const faviconOf = (container: HTMLElement) =>
  container.querySelector<HTMLImageElement>("img");

test("a public site's favicon loads without a referrer; a private host is never looked up", () => {
  const publicSite = render(<WebResultIcon url="https://example.com/page" />);
  const favicon = faviconOf(publicSite.container);
  expect(favicon?.src).toContain(encodeURIComponent("https://example.com"));
  expect(favicon).toHaveAttribute("referrerpolicy", "no-referrer");
  expect(favicon).toHaveAttribute("alt", "");

  for (const url of [
    "http://wiki.corp/page",
    "http://10.0.0.5/report",
    "http://intranet/home",
    "not a url",
  ])
    expect(faviconOf(render(<WebResultIcon url={url} />).container)).toBeNull();
});

test("a favicon that fails to load gives way to the globe for its host only", () => {
  const view = render(<WebResultIcon url="https://broken.example/page" />);
  fireEvent.error(faviconOf(view.container)!);
  expect(faviconOf(view.container)).toBeNull();

  view.rerender(<WebResultIcon url="https://example.org/page" />);
  expect(faviconOf(view.container)).not.toBeNull();
});
