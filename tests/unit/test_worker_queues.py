"""Single local worker and persisted logical-route regression gates."""

import asyncio

import pytest

from worker.queues import TASK_QUEUES, WORK_QUEUE, queue_for_task
from worker.settings import WorkerSettings, shutdown, startup


def test_all_supported_tasks_share_one_queue_and_worker() -> None:
    assert TASK_QUEUES == {
        "run_ingest": "ingest",
        "run_generation": "generation",
        "run_geojson_export": "export",
        "run_geopackage_export": "export",
    }
    for task, logical in TASK_QUEUES.items():
        assert queue_for_task(task=task, logical_queue=logical) == WORK_QUEUE
        assert queue_for_task(task=task, logical_queue="default") == WORK_QUEUE
    assert {fn.__name__ for fn in WorkerSettings.functions} == (
        set(TASK_QUEUES) | {"gc_orphan_artifacts"}
    )
    assert WorkerSettings.queue_name == WORK_QUEUE
    assert WorkerSettings.max_jobs == 1
    assert WorkerSettings.job_timeout == 3600
    assert "redis_settings" in vars(WorkerSettings)
    assert len(WorkerSettings.cron_jobs) == 1
    assert WorkerSettings.cron_jobs[0].name == "cron:gc_orphan_artifacts"


@pytest.mark.parametrize(
    ("task", "logical"),
    [
        ("run_generation", "export"),
        ("run_ingest", "generation"),
        ("run_geojson_export", "ingest"),
        ("run_geopackage_export", "analysis"),
        ("nonexistent", "default"),
        ("run_generation", "unconfigured"),
    ],
)
def test_misrouted_or_unknown_tasks_fail_closed(task: str, logical: str) -> None:
    with pytest.raises(ValueError):
        queue_for_task(task=task, logical_queue=logical)

def test_worker_owns_outbox_polling_lifecycle(monkeypatch) -> None:
    import worker.settings as worker_settings

    async def exercise() -> None:
        running = asyncio.Event()
        stopped = asyncio.Event()

        async def noop(_):
            pass

        class Dispatcher:
            def __init__(self, *, enqueuer):
                pass

            async def run_forever(self, *, stop):
                running.set()
                try:
                    await stop.wait()
                finally:
                    stopped.set()

        monkeypatch.setattr(worker_settings, "consolidate_queues", noop)
        monkeypatch.setattr(worker_settings, "configure_generation", noop)
        monkeypatch.setattr(worker_settings, "SqlAlchemyOutboxDispatcher", Dispatcher)
        ctx = {"redis": object()}
        await startup(ctx)
        await asyncio.wait_for(running.wait(), timeout=1)
        await shutdown(ctx)
        assert stopped.is_set()
        assert "outbox_task" not in ctx

    asyncio.run(exercise())
