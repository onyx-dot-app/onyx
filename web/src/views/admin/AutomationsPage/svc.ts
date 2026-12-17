import type {
  AdminScheduledTaskItem,
  AdminScheduledTaskTransfer,
} from "@onyx-ai/shared/api";
import { parseErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

interface TransferBody {
  new_owner_user_id: string;
}

async function post(url: string, body?: TransferBody): Promise<Response> {
  const res = await fetch(url, {
    method: "POST",
    headers:
      body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(
      await parseErrorDetail(res, `Request failed (${res.status})`)
    );
  }
  return res;
}

export async function pauseAutomation(
  taskId: string
): Promise<AdminScheduledTaskItem> {
  const res = await post(`${SWR_KEYS.adminScheduledTasks}/${taskId}/pause`);
  return res.json();
}

export async function transferAutomation(
  taskId: string,
  newOwnerUserId: string
): Promise<AdminScheduledTaskTransfer> {
  const res = await post(`${SWR_KEYS.adminScheduledTasks}/${taskId}/transfer`, {
    new_owner_user_id: newOwnerUserId,
  });
  return res.json();
}
