"""Real Redis routing, duplicate delivery and safe queue consolidation."""

import asyncio
import uuid

from arq.connections import RedisSettings, create_pool

from backend.app.core.config import settings
from backend.app.services.job_dispatcher import JobQueueMessage
from worker.outbox_dispatcher import ArqJobEnqueuer
from worker.queues import OLD_QUEUES, WORK_QUEUE, consolidate_queues


def test_shared_queue_preserves_pending_ids_and_retry_scores() -> None:
    async def exercise() -> None:
        redis = await create_pool(RedisSettings.from_dsn(settings.redis_url))
        job_ids: list[str] = []
        try:
            enqueuer = ArqJobEnqueuer(redis)
            for queue, payload in (
                ("generation", {"task": "run_generation", "run_id": str(uuid.uuid4())}),
                ("ingest", {"task": "run_ingest", "dataset_version_id": str(uuid.uuid4())}),
                ("export", {"task": "run_geojson_export"}),
                ("export", {"task": "run_geopackage_export"}),
            ):
                job_id = uuid.uuid4()
                key = f"job:{job_id}"
                job_ids.append(key)
                if queue != "generation":
                    payload["job_id"] = str(job_id)
                message = JobQueueMessage(
                    outbox_id=uuid.uuid4(), job_id=job_id, enqueue_key=key,
                    queue_name=queue, payload=dict(payload),
                )
                await enqueuer.enqueue(message)
                await enqueuer.enqueue(message)
                assert await redis.zscore(WORK_QUEUE, key) is not None

            # Move three jobs back to their pre-upgrade queues and retain the
            # fourth in the common queue. A duplicated member keeps its earliest score.
            for index, old_queue in enumerate(OLD_QUEUES):
                key = job_ids[index]
                await redis.zrem(WORK_QUEUE, key)
                await redis.zadd(old_queue, {key: 100 + index})
            await redis.zadd(OLD_QUEUES[0], {job_ids[3]: 50})
            payloads = [await redis.get(f"arq:job:{key}") for key in job_ids]
            assert all(payloads)
            for _ in range(2):
                await consolidate_queues(redis)
                for index, key in enumerate(job_ids):
                    expected = 100 + index if index < 3 else 50
                    assert await redis.zscore(WORK_QUEUE, key) == expected
                    assert await redis.get(f"arq:job:{key}") == payloads[index]
                for old_queue in OLD_QUEUES:
                    assert await redis.zcard(old_queue) == 0
        finally:
            for key in job_ids:
                for name in (WORK_QUEUE, *OLD_QUEUES):
                    await redis.zrem(name, key)
                await redis.delete(f"arq:job:{key}", f"arq:result:{key}")
            await redis.aclose()

    asyncio.run(exercise())
