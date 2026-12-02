"""One sequential ARQ worker for the local coursework application."""

import asyncio
from contextlib import suppress
from typing import Any

from arq import cron
from arq.connections import RedisSettings

from backend.app.adapters.artifact_store_factory import get_runtime_artifact_store
from backend.app.adapters.complete_generation_runtime import build_complete_generation_service
from backend.app.core.config import settings
from backend.app.db.outbox_dispatcher import SqlAlchemyOutboxDispatcher
from worker.outbox_dispatcher import ArqJobEnqueuer
from worker.queues import WORK_QUEUE, consolidate_queues
from worker.tasks import (
    gc_orphan_artifacts,
    run_generation,
    run_geojson_export,
    run_geopackage_export,
    run_ingest,
)


async def configure_generation(ctx: dict[str, Any]) -> None:
    ctx.setdefault(
        "generation_job_service",
        build_complete_generation_service(artifact_store=get_runtime_artifact_store()),
    )


async def startup(ctx: dict[str, Any]) -> None:
    # Old worker containers must be stopped before switching deployment versions.
    await consolidate_queues(ctx["redis"])
    await configure_generation(ctx)
    dispatcher = SqlAlchemyOutboxDispatcher(enqueuer=ArqJobEnqueuer(ctx["redis"]))
    ctx["outbox_task"] = asyncio.create_task(dispatcher.run_forever(stop=asyncio.Event()))


async def shutdown(ctx: dict[str, Any]) -> None:
    task = ctx.pop("outbox_task", None)
    if task is not None:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class WorkerSettings:
    on_startup = startup
    on_shutdown = shutdown
    functions = [run_ingest, run_generation, run_geojson_export, run_geopackage_export,
                 gc_orphan_artifacts]
    cron_jobs = [cron(gc_orphan_artifacts, minute={0}, second={0})]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    queue_name = WORK_QUEUE
    job_timeout = 60 * 60
    # A single local process must not launch several expensive GIS jobs at once.
    max_jobs = 1
