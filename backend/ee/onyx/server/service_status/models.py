from datetime import datetime

from pydantic import BaseModel


class RunningTask(BaseModel):
    task_name: str
    started_at: datetime | None


class CeleryWorker(BaseModel):
    # The worker's node name, such as "heavy@<host>".
    name: str
    # The most tasks that the worker runs at the same time.
    concurrency: int | None
    # False when the worker answered `stats` but not `active_queues` in time.
    # Its queues are then unknown, so a queue it reads can show no reader.
    queues_known: bool
    queues: list[str]
    running: list[RunningTask]
    # Tasks that the worker took from its queues and did not start yet.
    reserved_count: int


class WaitingTaskCount(BaseModel):
    task_name: str
    count: int
    # Messages whose expiry passed. A worker drops them when it reads them.
    expired_count: int


class CeleryQueue(BaseModel):
    name: str
    waiting_count: int
    oldest_enqueued_at: datetime | None
    # Counted from the oldest `read_count` messages only.
    waiting_tasks: list[WaitingTaskCount]
    read_count: int
    worker_names: list[str]


class CeleryStatus(BaseModel):
    checked_at: datetime
    workers: list[CeleryWorker]
    queues: list[CeleryQueue]
