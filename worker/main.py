"""One sequential worker, using the existing PostgreSQL jobs as its queue."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
import uuid
from datetime import UTC, datetime, timedelta
from threading import Event
from time import monotonic
from typing import Any

from sqlalchemy import and_, or_, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from backend.app.adapters.artifact_store_factory import get_runtime_artifact_store
from backend.app.adapters.complete_generation_runtime import build_complete_generation_service
from backend.app.application.ingest import ingest_idempotency_key
from backend.app.db.session import SessionLocal, engine
from backend.app.models.dataset import Dataset, DatasetVersion
from backend.app.models.generation_run import GenerationRun
from backend.app.models.job import Job
from backend.app.models.run_stage_result import RunStageResult
from core.urban_generator.domain.errors import (
    CancelledError,
    PermanentError,
    TransientError,
    UrbanGeneratorError,
)
from worker.tasks import (
    TaskRetry,
    gc_orphan_artifacts,
    run_generation,
    run_geojson_export,
    run_geopackage_export,
    run_ingest,
)

logger = logging.getLogger(__name__)
# Session-level advisory lock: one consumer per database, not one per job.
WORKER_LOCK = 5588039
TASKS = {
    "generation_run": run_generation,
    "ingest_dataset": run_ingest,
    "geojson_export": run_geojson_export,
    "geopackage_export": run_geopackage_export,
}


def ingest_version_id(job: Job) -> uuid.UUID:
    prefix = "dataset-version:"
    if not job.idempotency_key.startswith(prefix):
        raise ValueError("invalid ingest job identity")
    version_id = uuid.UUID(job.idempotency_key[len(prefix):])
    if job.idempotency_key != ingest_idempotency_key(version_id):
        raise ValueError("invalid ingest job identity")
    return version_id


def next_job(session: Session, *, now: datetime, deferred: set[uuid.UUID]) -> Job | None:
    """Select due work; service repositories still own atomic claims and outcomes."""
    retryable = Job.error_json["retryable"].as_boolean().is_(True)
    due = or_(
        Job.finished_at.is_(None),
        Job.error_json["retryable"].as_boolean().is_not(True),
        and_(Job.attempt_count <= 1, Job.finished_at <= now - timedelta(seconds=30)),
        and_(Job.attempt_count == 2, Job.finished_at <= now - timedelta(seconds=60)),
        and_(Job.attempt_count == 3, Job.finished_at <= now - timedelta(seconds=120)),
        and_(Job.attempt_count == 4, Job.finished_at <= now - timedelta(seconds=240)),
        Job.finished_at <= now - timedelta(seconds=300),
    )
    query = select(Job).where(
        Job.job_type.in_(tuple(TASKS)),
        Job.attempt_count < Job.max_attempts,
        or_(
            Job.status == "queued",
            and_(Job.status == "failed", Job.job_type != "generation_run", retryable),
        ),
        due,
    )
    if deferred:
        query = query.where(Job.id.not_in(deferred))
    return session.scalar(query.order_by(Job.created_at, Job.id).limit(1))


async def execute_job(ctx: dict[str, Any], job: Job) -> dict[str, object]:
    if job.job_type == "generation_run":
        if job.run_id is None:
            raise ValueError("generation job has no run")
        return await run_generation(ctx, str(job.run_id))
    if job.job_type == "ingest_dataset":
        return await run_ingest(ctx, str(job.id), str(ingest_version_id(job)))
    if job.job_type == "geojson_export":
        return await run_geojson_export(ctx, str(job.id))
    if job.job_type == "geopackage_export":
        return await run_geopackage_export(ctx, str(job.id))
    raise ValueError(f"unsupported job type: {job.job_type}")


def recover_job(job_id: uuid.UUID, *, interrupted: bool, running_only: bool = False) -> None:
    """Never replay a partially published generation or silently strand an active job."""
    now = datetime.now(UTC)
    with SessionLocal.begin() as session:
        candidate = session.get(Job, job_id)
        if candidate is None:
            return
        run = None
        if candidate.job_type == "generation_run" and candidate.run_id is not None:
            # Same lock order as generation state and cancellation.
            run = session.scalar(
                select(GenerationRun)
                .where(GenerationRun.id == candidate.run_id)
                .with_for_update()
            )
        job = session.scalar(
            select(Job).where(Job.id == job_id).with_for_update()
            .execution_options(populate_existing=True)
        )
        if job is None:
            return
        if running_only and job.status != "running":
            return
        if job.status not in {"queued", "running"}:
            # An error before a retry claim must not leave the same failed job
            # eligible for selection forever. Preserve already terminal outcomes.
            if not (
                job.status == "failed" and job.job_type != "generation_run"
                and job.error_json is not None and job.error_json.get("retryable") is True
                and job.attempt_count < job.max_attempts
            ):
                return
        message = "worker interrupted" if interrupted else "worker could not execute job"
        cancelled = run is not None and job.cancel_requested_at is not None
        retry = (
            interrupted and run is None and job.job_type != "generation_run"
            and job.attempt_count < job.max_attempts
        )
        error: UrbanGeneratorError
        if cancelled:
            error = CancelledError(message)
        elif retry:
            error = TransientError(message)
        else:
            error = PermanentError(message)
        job.record_failure(error)
        job.finished_at = now
        if run is not None and run.status in {"queued", "running"}:
            run.status = job.status
            run.finished_at = now
            run.error_json = {
                "error_class": job.error_class, "error_code": job.error_code,
                "message": message, "details": {}, "retryable": False,
            }
            for stage in session.scalars(
                select(RunStageResult).where(
                    RunStageResult.run_id == run.id, RunStageResult.status == "running",
                ).with_for_update()
            ):
                stage.status = job.status
                stage.finished_at = now
                stage.output_fingerprint = None
                stage.diagnostics_json = [
                    *stage.diagnostics_json,
                    {"code": "stage.worker_interrupted", "message": message, "level": "WARNING"},
                ]
        if job.job_type == "ingest_dataset":
            try:
                version_id = ingest_version_id(job)
            except ValueError:
                return
            version = session.scalar(
                select(DatasetVersion)
                .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
                .where(
                    DatasetVersion.id == version_id, Dataset.project_id == job.project_id,
                    DatasetVersion.status.in_(("uploaded", "processing")),
                ).with_for_update(of=DatasetVersion)
            )
            if version is not None:
                version.status = "failed"


def recover_interrupted() -> None:
    with SessionLocal() as session:
        ids = list(session.scalars(select(Job.id).where(
            Job.status == "running", Job.job_type.in_(tuple(TASKS)),
        )))
    for job_id in ids:
        recover_job(job_id, interrupted=True, running_only=True)


def worker_healthy(connection: Connection) -> bool:
    return bool(connection.scalar(text(
        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
        "AND classid = 0 AND objid = :key AND objsubid = 1 AND granted "
        "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()))"
    ), {"key": WORKER_LOCK}))


def build_worker_context() -> dict[str, Any]:
    return {
        "generation_job_service": build_complete_generation_service(
            artifact_store=get_runtime_artifact_store(),
        ),
    }


def run_worker(stop: Event) -> None:
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as lock:
        if not lock.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK}):
            raise RuntimeError("another worker already owns the PostgreSQL queue")
        try:
            recover_interrupted()
            ctx = build_worker_context()
            logger.info("PostgreSQL worker ready")
            deferred: dict[uuid.UUID, float] = {}
            next_gc = monotonic() + 3600
            while not stop.is_set():
                # Losing the lock connection must stop this consumer, not reconnect silently.
                if lock.invalidated:
                    raise RuntimeError("PostgreSQL worker lock connection was lost")
                lock.execute(text("SELECT 1"))
                tick = monotonic()
                deferred = {key: due for key, due in deferred.items() if due > tick}
                if tick >= next_gc:
                    try:
                        asyncio.run(gc_orphan_artifacts(ctx))
                    except Exception:
                        logger.exception("Artifact cleanup failed")
                    next_gc = monotonic() + 3600
                with SessionLocal() as session:
                    job = next_job(session, now=datetime.now(UTC), deferred=set(deferred))
                if job is None:
                    stop.wait(1)
                    continue
                try:
                    result = asyncio.run(execute_job(ctx, job))
                    logger.info("Job %s: %s", job.id, result["status"])
                except TaskRetry as exc:
                    recover_job(job.id, interrupted=True, running_only=True)
                    deferred[job.id] = monotonic() + exc.delay_seconds
                except Exception:
                    logger.exception("Job %s failed", job.id)
                    recover_job(job.id, interrupted=False)
        finally:
            if not lock.invalidated:
                lock.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK})


def main() -> None:
    if sys.argv[1:] == ["--health"]:
        with engine.connect() as connection:
            raise SystemExit(0 if worker_healthy(connection) else 1)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = Event()

    def request_stop(*_: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    run_worker(stop)


if __name__ == "__main__":
    main()
