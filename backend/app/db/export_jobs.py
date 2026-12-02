"""Shared database operations for both file export formats."""

import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.application.export_jobs import (
    ExportArtifactSnapshot,
    ExportClaim,
    ExportClaimDisposition,
    ExportJobContext,
)
from backend.app.application.layer_catalog import layer_catalog_for_context
from backend.app.db.job_admission import enforce_project_job_capacity
from backend.app.db.session import SessionLocal
from backend.app.db.vector_layer_query_repository import SqlAlchemyVectorLayerRepository
from backend.app.models.artifact import Artifact, ArtifactLifecycleState
from backend.app.models.dataset import Dataset, DatasetVersion
from backend.app.models.generation_run import GenerationRun
from backend.app.models.geojson_export import GeoJsonExport
from backend.app.models.geopackage_export import GeoPackageExport
from backend.app.models.job import Job
from backend.app.models.job_outbox import JobOutbox
from backend.app.models.project import Project
from core.urban_generator.domain import ArtifactRef, ArtifactStat, ArtifactState
from core.urban_generator.domain.errors import UrbanGeneratorError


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


class ExportSpec(Protocol):
    @property
    def dataset_version_id(self) -> uuid.UUID | None: ...
    @property
    def run_id(self) -> uuid.UUID | None: ...
    @property
    def layer_ids(self) -> tuple[str, ...]: ...
    @property
    def idempotency_key(self) -> str: ...


class ExportOutput(Protocol):
    @property
    def artifact(self) -> ArtifactStat: ...


class SqlAlchemyExportRepository[
    Spec: ExportSpec, ExportRow: (GeoJsonExport, GeoPackageExport), Snapshot, Output: ExportOutput,
](ABC):
    """Keep admission, ownership checks and write transactions identical across formats."""

    model: type[ExportRow]
    job_type: str
    format_name: str
    content_type: str
    not_found: type[LookupError]
    conflict: type[RuntimeError]

    def __init__(
        self, *, session_factory: Callable[[], Session] = SessionLocal,
        clock: Callable[[], datetime] | None = None,
        stale_after: timedelta = timedelta(minutes=70),
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock or (lambda: datetime.now(UTC))
        self._stale_after = stale_after

    def create(self, *, project_id: uuid.UUID, spec: Spec) -> Snapshot:
        with self._session_factory() as session, session.begin():
            project = session.scalar(
                select(Project.id).where(Project.id == project_id).with_for_update()
            )
            if project is None:
                raise self.not_found("project not found")
            self._validate_layers(session, project_id, spec)
            job = session.scalar(select(Job).where(
                Job.project_id == project_id, Job.job_type == self.job_type,
                Job.idempotency_key == spec.idempotency_key,
            ))
            if job is not None:
                export = session.get(self.model, job.id)
                if export is None or self._spec(export) != spec:
                    raise self.conflict("export idempotency collision with different request")
            else:
                job = create_export_job(
                    session, project_id=project_id, job_type=self.job_type,
                    idempotency_key=spec.idempotency_key,
                )
                export = self._new_export(job.id, spec)
                session.add(export)
                session.flush()
            return self._snapshot(session, job, export)

    def get(self, *, project_id: uuid.UUID, job_id: uuid.UUID) -> Snapshot:
        with self._session_factory() as session:
            job, export = self._load(session, job_id, project_id=project_id)
            return self._snapshot(session, job, export)

    def ready_artifact_ref(
        self, *, project_id: uuid.UUID, job_id: uuid.UUID,
    ) -> tuple[ArtifactRef, str, int]:
        with self._session_factory() as session:
            job, export = self._load(session, job_id, project_id=project_id)
            ref, size = ready_export_artifact(
                session, job=job, artifact_id=export.artifact_id, conflict=self.conflict,
            )
            return ref, self._filename(job.id, export), size

    def claim(self, *, job_id: uuid.UUID) -> ExportClaim[Spec]:
        now = self._clock()
        with self._session_factory() as session, session.begin():
            job, export = self._load(session, job_id, lock=True)
            disposition = ExportClaimDisposition(claim_export_job(
                job, artifact_id=export.artifact_id, now=now,
                stale_after=self._stale_after, conflict=self.conflict,
            ))
            context = None
            if disposition is ExportClaimDisposition.STARTED:
                context = ExportJobContext(
                    job.id, job.project_id, self._spec(export), job.attempt_count, job.max_attempts,
                )
            return ExportClaim(disposition, job.attempt_count, job.max_attempts, context)

    def complete(self, *, context: ExportJobContext[Spec], result: Output) -> None:
        self._validate_counts(context.spec, result)
        now = self._clock()
        with self._session_factory() as session, session.begin():
            job, export = self._load(session, context.job_id, lock=True)
            self._require_attempt(job, context)
            if self._spec(export) != context.spec:
                raise self.conflict("persisted export request changed")
            stat = result.artifact
            key = f"exports/{job.project_id}/{job.id}/{self._filename(job.id, export)}"
            if stat.ref.state is not ArtifactState.READY or stat.ref.key != key:
                raise self.conflict("export pipeline returned unexpected artifact")
            if stat.content_type != self.content_type:
                raise self.conflict("export artifact content type is invalid")
            export.artifact_id = publish_export_artifact(
                session, job=job, stat=stat, conflict=self.conflict,
            ).id
            self._store_counts(export, result)
            job.status = "succeeded"
            job.error_class = None
            job.error_code = None
            job.error_json = None
            job.finished_at = now

    def fail(self, *, context: ExportJobContext[Spec], error: UrbanGeneratorError) -> bool:
        if not isinstance(error, UrbanGeneratorError):
            raise TypeError("error must belong to the canonical error taxonomy")
        now = self._clock()
        with self._session_factory() as session, session.begin():
            job, _ = self._load(session, context.job_id, lock=True)
            self._require_attempt(job, context)
            job.record_failure(error)
            job.finished_at = now
            return error.retryable and job.attempt_count < job.max_attempts

    def _load(
        self, session: Session, job_id: uuid.UUID, *, project_id: uuid.UUID | None = None,
        lock: bool = False,
    ) -> tuple[Job, ExportRow]:
        statement = (
            select(Job, self.model).join(self.model, self.model.job_id == Job.id)
            .where(Job.id == job_id, Job.job_type == self.job_type)
        )
        if lock:
            statement = statement.with_for_update(of=(Job, self.model))
        row = session.execute(statement).one_or_none()
        if row is None:
            raise self.not_found(f"{self.format_name} export job not found")
        if project_id is not None and row[0].project_id != project_id:
            raise self.not_found("export job not found in project")
        return row[0], row[1]

    def _require_attempt(self, job: Job, context: ExportJobContext[Spec]) -> None:
        require_export_attempt(
            job, project_id=context.project_id, attempt_count=context.attempt_count,
            conflict=self.conflict,
        )

    def _validate_layers(self, session: Session, project_id: uuid.UUID, spec: Spec) -> None:
        if spec.dataset_version_id is not None:
            version_status = session.scalar(
                select(DatasetVersion.status)
                .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
                .where(
                    DatasetVersion.id == spec.dataset_version_id, Dataset.project_id == project_id,
                )
            )
            if version_status is None:
                raise self.not_found("dataset version not found in project")
            if version_status != "ready":
                raise self.conflict(f"{self.format_name} export requires a ready DatasetVersion")
        if spec.run_id is not None:
            run_status = session.scalar(
                select(GenerationRun.status)
                .where(GenerationRun.id == spec.run_id, GenerationRun.project_id == project_id)
            )
            if run_status is None:
                raise self.not_found("run not found in project")
            if run_status != "succeeded":
                raise self.conflict(f"{self.format_name} export requires a succeeded run")

        catalog = layer_catalog_for_context(
            project_id=project_id, dataset_version_id=spec.dataset_version_id, run_id=spec.run_id,
        )
        layers = SqlAlchemyVectorLayerRepository(session)
        for layer_id in spec.layer_ids:
            entry = catalog.get(layer_id)
            if entry is None:
                raise self.conflict("layer owner does not match export request")
            context = layers.get_context(entry)
            if context is None:
                raise self.not_found("layer owner not found in project")
            if not context.read_model_ready:
                raise self.conflict(f"run read model is not published for {layer_id}")

    def _artifact_snapshot(
        self, session: Session, job: Job, export: ExportRow,
    ) -> ExportArtifactSnapshot | None:
        if export.artifact_id is None:
            return None
        artifact = session.get(Artifact, export.artifact_id)
        if artifact is None:
            raise self.conflict("export artifact metadata is missing")
        return ExportArtifactSnapshot(
            artifact.id, self._filename(job.id, export), artifact.size_bytes,
            artifact.checksum, artifact.content_type or self.content_type,
        )

    @abstractmethod
    def _new_export(self, job_id: uuid.UUID, spec: Spec) -> ExportRow: ...

    @abstractmethod
    def _spec(self, export: ExportRow) -> Spec: ...

    @abstractmethod
    def _filename(self, job_id: uuid.UUID, export: ExportRow) -> str: ...

    @abstractmethod
    def _snapshot(self, session: Session, job: Job, export: ExportRow) -> Snapshot: ...

    @abstractmethod
    def _validate_counts(self, spec: Spec, result: Output) -> None: ...

    @abstractmethod
    def _store_counts(self, export: ExportRow, result: Output) -> None: ...
