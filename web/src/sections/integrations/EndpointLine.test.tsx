import { render, screen } from "@tests/setup/test-utils";
import EndpointLine from "@/sections/integrations/EndpointLine";
import { readEndpointLine } from "@/sections/integrations/RestEndpointFields";

describe("readEndpointLine", () => {
  it.each([
    [
      "GET /chat/sessions?project_id&page_size List chat sessions",
      { method: "GET", path: "/chat/sessions", summary: "List chat sessions" },
    ],
    [
      "DELETE /pets/{petId} Delete a pet",
      { method: "DELETE", path: "/pets/{petId}", summary: "Delete a pet" },
    ],
    ["POST /pets ", { method: "POST", path: "/pets", summary: "" }],
    ["post /pets?a", { method: "POST", path: "/pets", summary: "" }],
  ])("reads %j", (line, parsed) => {
    expect(readEndpointLine(line)).toEqual(parsed);
  });

  it.each(["", "List pets", "GET pets List pets"])(
    "gives null for %j",
    (line) => {
      expect(readEndpointLine(line)).toBeNull();
    }
  );
});

describe("EndpointLine", () => {
  it("shows the summary over the method and the path without its query", () => {
    render(<EndpointLine line="GET /pets?limit&page List pets" />);
    expect(screen.getByText("List pets")).toBeInTheDocument();
    expect(screen.getByText("GET")).toBeInTheDocument();
    expect(screen.getByText("/pets")).toBeInTheDocument();
    expect(screen.queryByText(/limit/)).not.toBeInTheDocument();
  });

  it("shows the path as the title when there is no summary", () => {
    render(<EndpointLine line="POST /pets " />);
    expect(screen.getAllByText("/pets")).toHaveLength(2);
  });
});
