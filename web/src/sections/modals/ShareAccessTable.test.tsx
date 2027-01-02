import { useState } from "react";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import { SvgLock, SvgOrganization } from "@opal/icons";
import { ShareScopeCards } from "@/sections/modals/ShareAccessTable";

function Harness({ onChange }: { onChange: (value: string) => void }) {
  const [value, setValue] = useState("PRIVATE");
  return (
    <ShareScopeCards
      label="Who can access"
      value={value}
      onChange={(next) => {
        setValue(next);
        onChange(next);
      }}
      options={[
        {
          value: "PRIVATE",
          title: "Only those invited",
          description: "Only invited people.",
          icon: SvgLock,
        },
        {
          value: "PUBLIC",
          title: "Anyone in your organization",
          description: "Everyone.",
          icon: SvgOrganization,
        },
      ]}
    />
  );
}

describe("ShareScopeCards", () => {
  it("keeps one tab stop on the picked card and moves the pick with the arrows", async () => {
    const user = setupUser();
    const onChange = jest.fn();
    render(<Harness onChange={onChange} />);

    await user.tab();
    const invited = screen.getByRole("radio", { name: "Only those invited" });
    expect(invited).toHaveFocus();

    await user.keyboard("{ArrowRight}");
    const organization = screen.getByRole("radio", {
      name: "Anyone in your organization",
    });
    expect(onChange).toHaveBeenCalledWith("PUBLIC");
    expect(organization).toHaveAttribute("aria-checked", "true");

    // Picking the picked card again changes nothing.
    onChange.mockClear();
    await user.click(organization);
    expect(onChange).not.toHaveBeenCalled();
  });
});
