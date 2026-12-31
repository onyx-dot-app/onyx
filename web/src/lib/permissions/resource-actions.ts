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
    "set_policy",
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

// Declare a resource's map as `permissions?: PermissionsOf<"CustomSkill">` to tie it to
// that vocabulary. Partial because a path that doesn't stamp sends `{}`.
export type PermissionsOf<R extends ResourceName> = Partial<
  Record<ResourceAction<R>, boolean>
>;

// Fail-closed: a missing resource or unstamped key reads as false, so a control the
// server hasn't authorized (or a new action an older client predates) never renders.
//
// `A` comes from the resource's map, so another resource's action doesn't type-check.
// The `never` branch covers what that misses: every key of `Partial<Record<A, boolean>>`
// is optional, so an index-signature map satisfies it while naming no resource at all.
export function can<
  A extends AnyResourceAction,
  P extends Partial<Record<A, boolean>>,
>(
  resource: (WithPermissions<A> & { permissions?: P }) | null | undefined,
  action: string extends keyof P ? never : A
): boolean {
  return resource?.permissions?.[action] ?? false;
}
