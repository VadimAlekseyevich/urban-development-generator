"""Validate persisted logical routes, then deliver to a single ARQ queue."""

from typing import Final

from arq.connections import ArqRedis

WORK_QUEUE: Final = "arq:queue"
OLD_QUEUES: Final = ("arq:queue:ingest", "arq:queue:generation", "arq:queue:export")
TASK_QUEUES: Final[dict[str, str]] = {
    "run_ingest": "ingest",
    "run_generation": "generation",
    "run_geojson_export": "export",
    "run_geopackage_export": "export",
}


def queue_for_task(*, task: str, logical_queue: str) -> str:
    expected = TASK_QUEUES.get(task)
    if expected is None:
        raise ValueError("unsupported outbox task")
    if logical_queue not in {expected, "default"}:
        raise ValueError(
            f"outbox task {task} must use {expected!r} logical queue "
            f"(got {logical_queue!r})"
        )
    return WORK_QUEUE


async def consolidate_queues(redis: ArqRedis) -> None:
    """Atomically move old queue members, retaining ARQ IDs and retry scores.

    The deployment must stop old consumers/producers first. Redis job payloads,
    in-progress keys, result keys and DB outbox identities are not rewritten.
    Repeating the operation is safe, including after a worker restart.
    """
    await redis.execute_command(
        "EVAL",
        """
        local args = {'ZUNIONSTORE', KEYS[1], #KEYS}
        for _, key in ipairs(KEYS) do table.insert(args, key) end
        table.insert(args, 'AGGREGATE')
        table.insert(args, 'MIN')
        local count = redis.call(unpack(args))
        redis.call('DEL', unpack(KEYS, 2))
        return count
        """,
        1 + len(OLD_QUEUES), WORK_QUEUE, *OLD_QUEUES,
    )
