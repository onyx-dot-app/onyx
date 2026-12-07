import { TaskStatus } from "@/lib/types";

export interface TaskQueueState {
  task_id: string;
  start: string;
  end: string;
  status: TaskStatus;
  start_time: string;
}

export type StartQueryHistoryExportResponse = { request_id: string };

export type CheckQueryHistoryExportStatusResponse = {
  status: TaskStatus;
};

export type SpinnerStatus = "static" | "spinning";
