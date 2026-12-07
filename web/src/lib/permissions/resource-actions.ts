export interface WithPermissions<
  A extends AnyResourceAction = AnyResourceAction,
> {
  permissions?: Partial<Record<A, boolean>>;
}

export const RESOURCE_ACTIONS = {
  CCPair: ["operate", "edit", "delete", "publish"],
  Agent: [
    "edit",
    "share",
    "view_stats",
    "delete",
    "publish",
    "feature",
    "list",
    "reorder",
  ],
  DocumentSet: ["edit", "manage_access", "delete", "publish"],
  Action: ["edit", "delete", "toggle", "authenticate"],
  MCPServer: ["edit", "delete", "authenticate", "manage_status"],
  CustomSkill: ["edit", "manage_access", "delete", "publish"],
  UserGroup: [
    "manage",
    "manage_members",
    "delete",
    "edit_permissions",
    "edit_token_limits",
  ],
} as const;

export type ResourceName = keyof typeof RESOURCE_ACTIONS;
export type ResourceAction<R extends ResourceName> =
  (typeof RESOURCE_ACTIONS)[R][number];

export type AnyResourceAction = ResourceAction<ResourceName>;

export type PermissionsOf<R extends ResourceName> = Partial<
  Record<ResourceAction<R>, boolean>
>;

export function can<
  A extends AnyResourceAction,
  P extends Partial<Record<A, boolean>>,
>(
  resource: (WithPermissions<A> & { permissions?: P }) | null | undefined,
  action: string extends keyof P ? never : A
): boolean {
  return resource?.permissions?.[action] ?? false;
}
