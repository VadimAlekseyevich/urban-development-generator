"""Storage for GeoPackage export requests and format-specific counts."""

import uuid

from sqlalchemy.orm import Session

from backend.app.application.geopackage_exports import (
    GEOPACKAGE_EXPORT_CONTENT_TYPE,
    GEOPACKAGE_EXPORT_JOB_TYPE,
    GeoPackageExportConflictError,
    GeoPackageExportNotFoundError,
    GeoPackageExportPipelineResult,
    GeoPackageExportSnapshot,
    GeoPackageExportSpec,
    GeoPackageLayerCount,
    geopackage_export_filename,
)
from backend.app.db.export_jobs import SqlAlchemyExportRepository
from backend.app.models.geopackage_export import GeoPackageExport
from backend.app.models.job import Job


class SqlAlchemyGeoPackageExportRepository(
    SqlAlchemyExportRepository[
        GeoPackageExportSpec, GeoPackageExport, GeoPackageExportSnapshot,
        GeoPackageExportPipelineResult,
    ],
):
    model = GeoPackageExport
    job_type = GEOPACKAGE_EXPORT_JOB_TYPE
    format_name = 'GeoPackage'
    content_type = GEOPACKAGE_EXPORT_CONTENT_TYPE
    not_found = GeoPackageExportNotFoundError
    conflict = GeoPackageExportConflictError

    def _new_export(self, job_id: uuid.UUID, spec: GeoPackageExportSpec) -> GeoPackageExport:
        return GeoPackageExport(
            job_id=job_id,
            layer_ids_json=list(spec.layer_ids),
            dataset_version_id=spec.dataset_version_id,
            run_id=spec.run_id,
            bbox_west=spec.bbox[0],
            bbox_south=spec.bbox[1],
            bbox_east=spec.bbox[2],
            bbox_north=spec.bbox[3],
            max_features_per_layer=spec.max_features_per_layer,
            max_total_features=spec.max_total_features,
            layer_feature_counts_json=None,
            artifact_id=None,
        )

    def _spec(self, export: GeoPackageExport) -> GeoPackageExportSpec:
        return GeoPackageExportSpec(
            layer_ids=tuple(export.layer_ids_json),
            dataset_version_id=export.dataset_version_id,
            run_id=export.run_id,
            bbox=export.bbox,
            max_features_per_layer=export.max_features_per_layer,
            max_total_features=export.max_total_features,
        )

    def _filename(self, job_id: uuid.UUID, export: GeoPackageExport) -> str:
        return geopackage_export_filename(job_id)

    def _validate_counts(
        self, spec: GeoPackageExportSpec, result: GeoPackageExportPipelineResult,
    ) -> None:
        if tuple(value.layer_id for value in result.layer_counts) != spec.layer_ids:
            raise GeoPackageExportConflictError(
                "export layer counts do not match immutable layer selection"
            )
        if any(
            value.feature_count > spec.max_features_per_layer
            for value in result.layer_counts
        ):
            raise GeoPackageExportConflictError(
                "export layer count is outside request cap"
            )
        if result.total_feature_count > spec.max_total_features:
            raise GeoPackageExportConflictError(
                "export total feature count is outside request cap"
            )

    def _store_counts(
        self, export: GeoPackageExport, result: GeoPackageExportPipelineResult,
    ) -> None:
        export.layer_feature_counts_json = {
            value.layer_id: value.feature_count for value in result.layer_counts
        }

    def _snapshot(
        self, session: Session,
        job: Job,
        export: GeoPackageExport,
    ) -> GeoPackageExportSnapshot:
        layer_counts: tuple[GeoPackageLayerCount, ...] | None = None
        if export.layer_feature_counts_json is not None:
            counts = export.layer_feature_counts_json
            if set(counts) != set(export.layer_ids_json):
                raise GeoPackageExportConflictError(
                    "persisted GeoPackage feature counts are inconsistent"
                )
            layer_counts = tuple(
                GeoPackageLayerCount(
                    layer_id=layer_id,
                    feature_count=counts[layer_id],
                )
                for layer_id in export.layer_ids_json
            )

        snapshot = GeoPackageExportSnapshot(
            job_id=job.id,
            project_id=job.project_id,
            status=job.status,
            attempt_count=job.attempt_count,
            max_attempts=job.max_attempts,
            layer_ids=tuple(export.layer_ids_json),
            dataset_version_id=export.dataset_version_id,
            run_id=export.run_id,
            bbox=export.bbox,
            max_features_per_layer=export.max_features_per_layer,
            max_total_features=export.max_total_features,
            artifact=self._artifact_snapshot(session, job, export),
            layer_counts=layer_counts,
            error_class=job.error_class,
            error_code=job.error_code,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )
        if snapshot.total_feature_count is not None and (
            snapshot.total_feature_count > export.max_total_features
        ):
            raise GeoPackageExportConflictError(
                "persisted GeoPackage feature counts exceed request cap"
            )
        return snapshot
