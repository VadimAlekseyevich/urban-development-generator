"""Storage for GeoJson export requests and format-specific counts."""

import uuid

from sqlalchemy.orm import Session

from backend.app.application.geojson_exports import (
    GEOJSON_EXPORT_CONTENT_TYPE,
    GEOJSON_EXPORT_JOB_TYPE,
    GeoJsonExportConflictError,
    GeoJsonExportNotFoundError,
    GeoJsonExportPipelineResult,
    GeoJsonExportSnapshot,
    GeoJsonExportSpec,
    geojson_export_filename,
)
from backend.app.db.export_jobs import SqlAlchemyExportRepository
from backend.app.models.geojson_export import GeoJsonExport
from backend.app.models.job import Job


class SqlAlchemyGeoJsonExportRepository(
    SqlAlchemyExportRepository[
        GeoJsonExportSpec, GeoJsonExport, GeoJsonExportSnapshot, GeoJsonExportPipelineResult,
    ],
):
    model = GeoJsonExport
    job_type = GEOJSON_EXPORT_JOB_TYPE
    format_name = 'GeoJSON'
    content_type = GEOJSON_EXPORT_CONTENT_TYPE
    not_found = GeoJsonExportNotFoundError
    conflict = GeoJsonExportConflictError

    def _new_export(self, job_id: uuid.UUID, spec: GeoJsonExportSpec) -> GeoJsonExport:
        return GeoJsonExport(
            job_id=job_id,
            layer_id=spec.layer_id,
            dataset_version_id=spec.dataset_version_id,
            run_id=spec.run_id,
            bbox_west=spec.bbox[0],
            bbox_south=spec.bbox[1],
            bbox_east=spec.bbox[2],
            bbox_north=spec.bbox[3],
            max_features=spec.max_features,
            feature_count=None,
            artifact_id=None,
        )

    def _spec(self, export: GeoJsonExport) -> GeoJsonExportSpec:
        return GeoJsonExportSpec(
            layer_id=export.layer_id,
            dataset_version_id=export.dataset_version_id,
            run_id=export.run_id,
            bbox=export.bbox,
            max_features=export.max_features,
        )

    def _filename(self, job_id: uuid.UUID, export: GeoJsonExport) -> str:
        return geojson_export_filename(export.layer_id, job_id)

    def _validate_counts(
        self, spec: GeoJsonExportSpec, result: GeoJsonExportPipelineResult,
    ) -> None:
        if not 0 <= result.feature_count <= spec.max_features:
            raise GeoJsonExportConflictError("export feature count is outside request cap")

    def _store_counts(self, export: GeoJsonExport, result: GeoJsonExportPipelineResult) -> None:
        export.feature_count = result.feature_count

    def _snapshot(
        self, session: Session,
        job: Job,
        export: GeoJsonExport,
    ) -> GeoJsonExportSnapshot:
        return GeoJsonExportSnapshot(
            job_id=job.id,
            project_id=job.project_id,
            status=job.status,
            attempt_count=job.attempt_count,
            max_attempts=job.max_attempts,
            layer_id=export.layer_id,
            dataset_version_id=export.dataset_version_id,
            run_id=export.run_id,
            bbox=export.bbox,
            max_features=export.max_features,
            artifact=self._artifact_snapshot(session, job, export),
            feature_count=export.feature_count,
            error_class=job.error_class,
            error_code=job.error_code,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )
