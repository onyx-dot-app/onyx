import { renderHook } from "@tests/setup/test-utils";
import { useSkillActions } from "@/lib/customize/hooks";
import { placeItem } from "@/lib/customize/placement";
import {
  ORGANIZATION_LIBRARY,
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";
import type { Skill } from "@/lib/skills/types";

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-me", email: "me@example.com" },
    adminCapabilities: ["admin"],
  }),
}));
jest.mock("@/lib/marketplaces/hooks", () => ({
  useMarketplaces: () => ({ marketplaces: [] }),
}));

function actionsOf(skill: Skill) {
  const { result } = renderHook(() =>
    useSkillActions({
      enablement: { isPending: () => false, setEnabled: jest.fn() },
      onShare: jest.fn(),
      onDelete: jest.fn(),
    })
  );
  const placement = placeItem({ kind: skill.kind, skill });
  if (!placement) throw new Error("The item has no placement.");
  return result.current(skill, placement);
}

function adminLink(skill: Skill) {
  return actionsOf(skill).admin;
}

describe("useSkillActions", () => {
  it("gives an admin no Manage in Admin on a built-in, whose admin page is read-only", () => {
    for (const kind of ["skill", "plugin"] as const) {
      expect(
        adminLink(builtinFixture({ kind, name: "deep-research" }))
      ).toBeNull();
    }
  });

  it("gives an admin Manage in Admin on an organization skill and plugin", () => {
    for (const kind of ["skill", "plugin"] as const) {
      expect(
        adminLink(customFixture({ kind, marketplace: ORGANIZATION_LIBRARY }))
          ?.title
      ).toBe("Manage in Admin");
    }
  });

  it("gives Delete only for the user's own item that the server lets them delete", () => {
    const own = { user_permission: "OWNER" as const, is_personal: true };
    expect(actionsOf(customFixture(own)).delete).not.toBeNull();
    expect(
      actionsOf(customFixture({ ...own, can_delete: false })).delete
    ).toBeNull();
  });
});
