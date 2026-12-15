import { render } from "@tests/setup/test-utils";
import MinimalMarkdown from "@/components/chat/MinimalMarkdown";
import {
  renderMarkdown,
  useMarkdownComponents,
} from "@/lib/timeline/chat/message/messageComponents/markdownUtils";

function ReportMarkdown({ content }: { content: string }) {
  return renderMarkdown(content, useMarkdownComponents(undefined));
}

test("a report's $…$ math leaves other views' math settings as they are", () => {
  const report = render(<ReportMarkdown content="Energy is $E = mc^2$." />);
  expect(report.container.querySelector(".katex")).not.toBeNull();
  report.unmount();

  const { container } = render(
    <MinimalMarkdown content="It costs $5 and $10." />
  );

  expect(container.querySelector(".katex")).toBeNull();
  expect(container).toHaveTextContent("It costs $5 and $10.");
});
