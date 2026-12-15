import {
  fetchErrorDetail,
  fetchErrorFrom,
  parseErrorDetail,
} from "@/lib/fetcher";
import type { TransferPrivatePluginsResponse } from "@/views/admin/UsersPage/types";

export async function deactivateUser(email: string): Promise<void> {
  const res = await fetch("/api/manage/admin/deactivate-user", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_email: email }),
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to deactivate user"));
  }
}

export async function activateUser(email: string): Promise<void> {
  const res = await fetch("/api/manage/admin/activate-user", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_email: email }),
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to activate user"));
  }
}

export async function deleteUser(email: string): Promise<void> {
  const res = await fetch("/api/manage/admin/delete-user", {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_email: email }),
  });
  if (!res.ok) {
    const error = await fetchErrorFrom(res, "Failed to delete user");
    error.message = fetchErrorDetail(error) ?? error.message;
    throw error;
  }
}

export async function transferPrivatePlugins(
  email: string,
  newOwnerUserId: string
): Promise<TransferPrivatePluginsResponse> {
  const res = await fetch("/api/manage/admin/transfer-private-plugins", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      user_email: email,
      new_owner_user_id: newOwnerUserId,
    }),
  });
  if (!res.ok) {
    throw new Error(
      await parseErrorDetail(res, "Failed to transfer private plugins")
    );
  }
  return res.json();
}

export async function setUserAdminAccess(
  email: string,
  isAdmin: boolean
): Promise<void> {
  const res = await fetch("/api/manage/admin/users/admin-access", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_email: email, is_admin: isAdmin }),
  });
  if (!res.ok) {
    throw new Error(
      await parseErrorDetail(res, "Failed to update admin access")
    );
  }
}

export async function addUserToGroup(
  groupId: number,
  userId: string
): Promise<void> {
  const res = await fetch(`/api/manage/admin/user-group/${groupId}/add-users`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_ids: [userId] }),
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to add user to group"));
  }
}

export async function removeUserFromGroup(
  groupId: number,
  currentUserIds: string[],
  userIdToRemove: string,
  ccPairIds: number[]
): Promise<void> {
  const res = await fetch(`/api/manage/admin/user-group/${groupId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      user_ids: currentUserIds.filter((id) => id !== userIdToRemove),
      cc_pair_ids: ccPairIds,
    }),
  });
  if (!res.ok) {
    throw new Error(
      await parseErrorDetail(res, "Failed to remove user from group")
    );
  }
}

export async function cancelInvite(email: string): Promise<void> {
  const res = await fetch("/api/manage/admin/remove-invited-user", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_email: email }),
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to cancel invite"));
  }
}

export async function approveRequest(email: string): Promise<void> {
  const res = await fetch("/api/tenants/users/invite/approve", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email }),
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to approve request"));
  }
}

const INVITE_REQUEST_TIMEOUT_MS = 30_000;

export async function inviteUsers(emails: string[]): Promise<void> {
  let res: Response;
  try {
    res = await fetch("/api/manage/admin/users", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ emails }),
      // Seat enforcement can stall server-side (control-plane + Stripe round
      // trips under a tenant lock); bound the wait so the failure surfaces.
      signal: AbortSignal.timeout(INVITE_REQUEST_TIMEOUT_MS),
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "TimeoutError") {
      throw new Error(
        "The invite request timed out. The invites may still be processing. Check the user list before retrying."
      );
    }
    throw err;
  }
  if (!res.ok) {
    // The error keeps the body: a playground refusal offers to talk to sales.
    throw await fetchErrorFrom(res, "Failed to invite users");
  }
}

export async function resetPassword(
  email: string
): Promise<{ user_id: string; new_password: string }> {
  const res = await fetch("/api/password/reset_password", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_email: email }),
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to reset password"));
  }
  return res.json();
}

export async function downloadUsersCsv(): Promise<void> {
  const res = await fetch("/api/manage/users/download");
  if (!res.ok) {
    throw new Error(
      await parseErrorDetail(res, "Failed to download users CSV")
    );
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  const ts = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  a.download = `onyx_users_${ts}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}
