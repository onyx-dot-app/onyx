import { Permission } from "@/lib/types";
import { hasAnyAdminPermission } from "@/lib/permissions/utils";
import { previewPermissions } from "./DevMode";

it("keeps curator capabilities scoped and basic users out of admin navigation", () => {
  const basic = previewPermissions("basic");
  const curator = previewPermissions("curator");
  const admin = previewPermissions("admin");
  expect(hasAnyAdminPermission(basic.adminCapabilities)).toBe(false);
  expect(curator.permissions).toEqual(basic.permissions);
  expect(curator.adminCapabilities).toContain(Permission.MANAGE_CONNECTORS);
  expect(curator.adminCapabilities).not.toContain(
    Permission.FULL_ADMIN_PANEL_ACCESS
  );
  expect(admin.permissions).toContain(Permission.FULL_ADMIN_PANEL_ACCESS);
});
