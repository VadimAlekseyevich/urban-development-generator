"""Shared database operations for both file export formats."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.job_admission import enforce_project_job_capacity
from backend.app.models.artifact import Artifact, ArtifactLifecycleState
from backend.app.models.job import Job
from backend.app.models.job_outbox import JobOutbox
from core.urban_generator.domain import ArtifactRef, ArtifactStat, ArtifactState


def create_export_job(
    session: Session, *, project_id: uuid.UUID, job_type: str, idempotency_key: str,
) -> Job:
    enforce_project_job_capacity(session, project_id=project_id, job_type=job_type)
    job = Job(
        id=uuid.uuid4(), project_id=project_id, run_id=None, job_type=job_type,
        idempotency_key=idempotency_key, status="queued", attempt_count=0, max_attempts=3,
    )
    session.add(job)
    session.flush()
    session.add(JobOutbox(
        job_id=job.id, queue_name="export",
        payload={"task": f"run_{job_type}", "job_id": str(job.id)}, status="pending",
    ))
    return job


def claim_export_job(
    job: Job, *, artifact_id: uuid.UUID | None, now: datetime,
    stale_after: timedelta, conflict: type[RuntimeError],
) -> str:
    if job.status == "succeeded":
        if artifact_id is None:
            raise conflict("succeeded export job has no artifact")
        return "already_succeeded"
    if job.status == "cancelled" or job.attempt_count >= job.max_attempts:
        return "exhausted"
    if (
        job.status == "running" and job.started_at is not None
        and now - job.started_at < stale_after
    ):
        return "in_progress"
    if job.status not in {"queued", "failed", "running"}:
        raise conflict(f"unsupported export job status: {job.status}")
    job.status = "running"
    job.attempt_count += 1
    job.error_class = None
    job.error_code = None
    job.error_json = None
    job.started_at = now
    job.finished_at = None
    return "started"


def require_export_attempt(
    job: Job, *, project_id: uuid.UUID, attempt_count: int, conflict: type[RuntimeError],
) -> None:
    if (
        job.status != "running" or job.project_id != project_id
        or job.attempt_count != attempt_count
    ):
        raise conflict("export job attempt is no longer current")


def ready_export_artifact(
    session: Session, *, job: Job, artifact_id: uuid.UUID | None,
    conflict: type[RuntimeError],
) -> tuple[ArtifactRef, int]:
    if job.status != "succeeded" or artifact_id is None:
        raise conflict("export artifact is not ready")
    artifact = session.get(Artifact, artifact_id)
    if (
        artifact is None or artifact.state != ArtifactLifecycleState.REFERENCED.value
        or artifact.owner_type != "job" or artifact.owner_id != job.id
    ):
        raise conflict("export artifact ownership is inconsistent")
    prefix = "artifact://"
    if not artifact.uri.startswith(prefix) or len(artifact.uri) <= len(prefix):
        raise conflict("export artifact URI is invalid")
    return ArtifactRef(artifact.uri[len(prefix):], ArtifactState.READY), artifact.size_bytes


def publish_export_artifact(
    session: Session, *, job: Job, stat: ArtifactStat, conflict: type[RuntimeError],
) -> Artifact:
    uri = f"artifact://{stat.ref.key}"
    artifact = session.scalar(select(Artifact).where(Artifact.uri == uri))
    if artifact is None:
        artifact = Artifact(
            uri=uri, checksum=stat.checksum, size_bytes=stat.size_bytes,
            content_type=stat.content_type, state=ArtifactLifecycleState.TEMPORARY.value,
            owner_type=None, owner_id=None,
        )
        session.add(artifact)
        session.flush()
        artifact.transition_to(ArtifactLifecycleState.READY)
        session.flush()
        artifact.transition_to(ArtifactLifecycleState.REFERENCED, owner_type="job", owner_id=job.id)
        session.flush()
    elif (
        artifact.checksum != stat.checksum or artifact.size_bytes != stat.size_bytes
        or artifact.content_type != stat.content_type
        or artifact.state != ArtifactLifecycleState.REFERENCED.value
        or artifact.owner_type != "job" or artifact.owner_id != job.id
    ):
        raise conflict("existing artifact metadata does not match export")
    return artifact
