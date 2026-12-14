import { render, screen, setupUser } from "@tests/setup/test-utils";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { useState } from "react";
import {
  EndpointLinesField,
  parseEndpointLine,
  readEndpointLine,
  serializeEndpointRow,
} from "@/sections/integrations/RestEndpointFields";
import messages from "@/i18n/messages/en.json";

const epCopy = messages.admin.integrations.add.rest.endpoints;

function ControlledField({
  initial = "",
  lineErrors = [],
  showErrors = false,
}: {
  initial?: string;
  lineErrors?: { line: number; message: string }[];
  showErrors?: boolean;
}) {
  const [value, setValue] = useState(initial);
  return (
    <>
      <EndpointLinesField
        value={value}
        onChange={setValue}
        lineErrors={lineErrors}
        showErrors={showErrors}
        disabled={false}
      />
      <output data-testid="serialized">{value}</output>
    </>
  );
}

describe("parseEndpointLine / serializeEndpointRow", () => {
  test("round-trips method, path with query params, and multi-word name", () => {
    const line = "GET /tickets?status&limit List open tickets";
    const parsed = parseEndpointLine(line);
    expect(parsed).toEqual({
      method: "GET",
      path: "/tickets?status&limit",
      name: "List open tickets",
      raw: line,
    });
    expect(serializeEndpointRow(parsed)).toBe(line);
  });

  test("handles lowercase methods and path parameters", () => {
    const parsed = parseEndpointLine("delete /tickets/{id} Delete a ticket");
    expect(parsed).toEqual({
      method: "DELETE",
      path: "/tickets/{id}",
      name: "Delete a ticket",
      raw: "delete /tickets/{id} Delete a ticket",
    });
    expect(serializeEndpointRow({ ...parsed, raw: undefined })).toBe(
      "DELETE /tickets/{id} Delete a ticket"
    );
  });

  test("preserves unrecognized raw lines without losing text", () => {
    const raw = "TRACE /debug Debug endpoint";
    const parsed = parseEndpointLine(raw);
    expect(parsed.raw).toBe(raw);
    expect(serializeEndpointRow(parsed)).toBe(raw);
  });

  test("percent-encodes spaces in path so serialization never truncates it into the name", () => {
    expect(
      serializeEndpointRow({
        method: "GET",
        path: "/v1/my items",
        name: "List items",
      })
    ).toBe("GET /v1/my%20items List items");
  });

  test("preserves U+FEFF in query parameter names when round-tripping", () => {
    const line = "GET /items?a\uFEFFb List items";
    const parsed = parseEndpointLine(line);
    expect(parsed).toEqual({
      method: "GET",
      path: "/items?a\uFEFFb",
      name: "List items",
      raw: line,
    });
    expect(serializeEndpointRow({ ...parsed, raw: undefined })).toBe(line);
  });

  test("keeps the path and the name of a line with a method that is not valid", () => {
    expect(parseEndpointLine("GTE /tickets List tickets")).toEqual({
      method: null,
      path: "/tickets",
      name: "List tickets",
      raw: "GTE /tickets List tickets",
    });
    expect(parseEndpointLine("/tickets List tickets")).toEqual({
      method: null,
      path: "/tickets",
      name: "List tickets",
      raw: "/tickets List tickets",
    });
  });

  test("does not write a name with no path into the place of the path", () => {
    expect(
      serializeEndpointRow({ method: "GET", path: "", name: "List tickets" })
    ).toBe("GET");
    expect(
      serializeEndpointRow({ method: null, path: "", name: "Broken" })
    ).toBe("?");
  });

  test("serializes empty rows to an empty string", () => {
    expect(serializeEndpointRow({ method: "POST", path: "  ", name: "" })).toBe(
      ""
    );
  });
});

describe("EndpointLinesField", () => {
  test("adds, edits, removes structured rows and toggles text mode", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    render(<ControlledField />);

    await user.type(
      screen.getByRole("textbox", { name: "Path for endpoint 1" }),
      "/tickets?status"
    );
    await user.type(
      screen.getByRole("textbox", { name: "Name for endpoint 1" }),
      "List tickets"
    );

    await user.click(screen.getByRole("button", { name: epCopy.add }));
    await user.click(
      screen.getByRole("combobox", { name: "Method for endpoint 2" })
    );
    await user.click(await screen.findByRole("option", { name: "POST" }));
    await user.type(
      screen.getByRole("textbox", { name: "Path for endpoint 2" }),
      "/tickets"
    );
    await user.type(
      screen.getByRole("textbox", { name: "Name for endpoint 2" }),
      "Create ticket"
    );

    expect(screen.getByTestId("serialized")).toHaveTextContent(
      "GET /tickets?status List tickets POST /tickets Create ticket"
    );

    // Toggle to raw text mode and verify synced lines
    await user.click(screen.getByRole("button", { name: epCopy.editAsText }));
    const textarea = screen.getByRole("textbox", { name: epCopy.title });
    expect(textarea).toHaveValue(
      "GET /tickets?status List tickets\nPOST /tickets Create ticket"
    );

    // Toggle back to structured view and remove row 1
    await user.click(
      screen.getByRole("button", { name: epCopy.structuredView })
    );
    await user.click(screen.getByRole("button", { name: "Remove endpoint 1" }));
    expect(
      screen.getByRole("textbox", { name: "Path for endpoint 1" })
    ).toHaveValue("/tickets");
    expect(
      screen.getByRole("textbox", { name: "Name for endpoint 1" })
    ).toHaveValue("Create ticket");
  });

  test("renders server line errors directly under the corresponding row", () => {
    render(
      <ControlledField
        initial={"GET /tickets List tickets\nPOST tickets Create ticket"}
        lineErrors={[
          {
            line: 1,
            message: "Put a path that starts with / after the method.",
          },
        ]}
      />
    );
    expect(
      screen.getByText("Put a path that starts with / after the method.")
    ).toBeInTheDocument();
  });

  test("a change to one row keeps the text of the other lines", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    render(<ControlledField initial={"GET /a  b Read AB"} />);
    await user.click(screen.getByRole("button", { name: epCopy.add }));
    await user.type(
      screen.getByRole("textbox", { name: "Path for endpoint 2" }),
      "/c"
    );
    await user.click(screen.getByRole("button", { name: epCopy.editAsText }));
    expect(screen.getByRole("textbox", { name: epCopy.title })).toHaveValue(
      "GET /a  b Read AB\nGET /c"
    );
  });

  test("a new method repairs a line and keeps its path and name", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    render(<ControlledField initial={"GTE /tickets List tickets"} />);
    expect(
      screen.getByRole("textbox", { name: "Path for endpoint 1" })
    ).toHaveValue("/tickets");
    await user.click(
      screen.getByRole("combobox", { name: "Method for endpoint 1" })
    );
    await user.click(await screen.findByRole("option", { name: "POST" }));
    expect(screen.getByTestId("serialized")).toHaveTextContent(
      "POST /tickets List tickets"
    );
  });

  test("a name with no path stays in its field after a text edit", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    render(<ControlledField />);
    await user.type(
      screen.getByRole("textbox", { name: "Name for endpoint 1" }),
      "List tickets"
    );
    expect(screen.getByTestId("serialized")).toHaveTextContent(/^GET$/);
    await user.click(screen.getByRole("button", { name: epCopy.editAsText }));
    await user.type(
      screen.getByRole("textbox", { name: epCopy.title }),
      "{Enter}GET /c Read C"
    );
    await user.click(
      screen.getByRole("button", { name: epCopy.structuredView })
    );
    expect(
      screen.getByRole("textbox", { name: "Path for endpoint 1" })
    ).toHaveValue("");
    expect(
      screen.getByRole("textbox", { name: "Name for endpoint 1" })
    ).toHaveValue("List tickets");
    expect(
      screen.getByRole("textbox", { name: "Name for endpoint 2" })
    ).toHaveValue("Read C");
  });

  test("removes the only row when its line has only a method that is not valid", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    render(<ControlledField initial="GTE" />);
    await user.click(screen.getByRole("button", { name: "Remove endpoint 1" }));
    expect(screen.getByTestId("serialized")).toBeEmptyDOMElement();
  });

  test("a text edit of one line keeps the row of a second line with the same text", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    render(<ControlledField />);
    await user.type(
      screen.getByRole("textbox", { name: "Name for endpoint 1" }),
      "A"
    );
    await user.click(screen.getByRole("button", { name: epCopy.add }));
    await user.type(
      screen.getByRole("textbox", { name: "Name for endpoint 2" }),
      "B"
    );
    await user.click(screen.getByRole("button", { name: epCopy.editAsText }));
    const text = screen.getByRole("textbox", { name: epCopy.title });
    expect(text).toHaveValue("GET\nGET");
    await user.type(text, "POST", {
      initialSelectionStart: 0,
      initialSelectionEnd: 3,
    });
    expect(text).toHaveValue("POST\nGET");
    await user.click(
      screen.getByRole("button", { name: epCopy.structuredView })
    );
    expect(
      screen.getByRole("textbox", { name: "Name for endpoint 2" })
    ).toHaveValue("B");
  });
});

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
