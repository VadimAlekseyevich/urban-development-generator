from __future__ import annotations

import uuid
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.application.infrastructure_layers import (
    InfrastructureAgeCoverageSummary,
    InfrastructureDemandFeature,
    InfrastructureFacilityAccessibilitySummary,
    InfrastructureFeature,
    InfrastructureMetricsSummary,
    InfrastructureOrigin,
    InfrastructureRawMetricSummary,
    InfrastructureRunContext,
    InfrastructureRunSummary,
)
from backend.app.application.source_layers import SourceLayerBbox
from backend.app.db.geojson import json_object_or_empty
from backend.app.db.layer_queries import (
    project_exists,
    run_context_row,
    run_summary_rows,
)
from backend.app.db.vector_layer_query_repository import SqlAlchemyVectorLayerRepository
from backend.app.models.generated_entity import GeneratedInfrastructure
from backend.app.models.generation_run import (
    GenerationRun,
    generation_run_dataset_versions,
)
from backend.app.models.source_layer import SourceFacility


def _mapping(value: object, *, field_name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be an object")
    return {str(key): item for key, item in value.items()}


def _string(value: object, *, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field_name} must be a non-empty string")
    return value


def _number(value: object, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be numeric")
    return float(value)


def _optional_number(value: object, *, field_name: str) -> float | None:
    if value is None:
        return None
    return _number(value, field_name=field_name)


def _integer(value: object, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    return value


def _optional_integer(value: object, *, field_name: str) -> int | None:
    if value is None:
        return None
    return _integer(value, field_name=field_name)


def _optional_string(value: object, *, field_name: str) -> str | None:
    if value is None:
        return None
    return _string(value, field_name=field_name)


class SqlAlchemyInfrastructureLayerQueryRepository:
    """PostGIS adapter for bounded run-scoped S10 infrastructure read-models."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        return project_exists(self._session, project_id)

    def list_runs(
        self,
        *,
        project_id: uuid.UUID,
    ) -> list[InfrastructureRunSummary]:
        existing_count = (
            select(func.count())
            .select_from(SourceFacility)
            .join(
                generation_run_dataset_versions,
                generation_run_dataset_versions.c.dataset_version_id
                == SourceFacility.dataset_version_id,
            )
            .where(generation_run_dataset_versions.c.run_id == GenerationRun.id)
            .correlate(GenerationRun)
            .scalar_subquery()
        )
        generated_count = (
            select(func.count())
            .select_from(GeneratedInfrastructure)
            .where(GeneratedInfrastructure.run_id == GenerationRun.id)
            .correlate(GenerationRun)
            .scalar_subquery()
        )
        rows = run_summary_rows(
            self._session, project_id,
            existing_count.label("existing_facility_count"),
            generated_count.label("generated_facility_count"),
        )
        return [
            InfrastructureRunSummary(
                id=row["id"],
                project_id=row["project_id"],
                status=row["status"],
                mode=row["mode"],
                seed=row["seed"],
                working_srid=row["working_srid"],
                existing_facility_count=int(row["existing_facility_count"] or 0),
                generated_facility_count=int(row["generated_facility_count"] or 0),
                created_at=row["created_at"],
                finished_at=row["finished_at"],
            )
            for row in rows
        ]

    def get_run_context(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> InfrastructureRunContext | None:
        row = run_context_row(self._session, project_id=project_id, run_id=run_id)
        if row is None:
            return None
        return InfrastructureRunContext(
            project_id=row["project_id"],
            run_id=row["id"],
            working_srid=row["working_srid"],
            status=row["status"],
        )

    def read_model_exists(self, *, run_id: uuid.UUID) -> bool:
        raw_metrics = self._session.scalar(
            select(GenerationRun.metrics_json).where(GenerationRun.id == run_id)
        )
        if not isinstance(raw_metrics, dict):
            return False
        payload = raw_metrics.get("infrastructure")
        return (
            isinstance(payload, dict)
            and isinstance(payload.get("read_model_version"), str)
        )

    def get_metrics(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> InfrastructureMetricsSummary | None:
        row = self._session.execute(
            select(
                GenerationRun.project_id,
                GenerationRun.id,
                GenerationRun.metrics_json,
            ).where(
                GenerationRun.id == run_id,
                GenerationRun.project_id == project_id,
            )
        ).mappings().one_or_none()
        if row is None or not isinstance(row["metrics_json"], dict):
            return None
        payload = row["metrics_json"].get("infrastructure")
        if not isinstance(payload, dict):
            return None
        return self._metrics_summary(
            project_id=row["project_id"],
            run_id=row["id"],
            payload=payload,
        )

    def list_facilities(
        self,
        *,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
        origin: InfrastructureOrigin | None = None,
    ) -> list[InfrastructureFeature]:
        if origin == "existing":
            return self._list_existing(
                run_id=run_id,
                working_srid=working_srid,
                bbox=bbox,
                limit=limit,
            )
        if origin == "generated":
            return self._list_generated(
                run_id=run_id,
                working_srid=working_srid,
                bbox=bbox,
                limit=limit,
            )

        existing = self._list_existing(
            run_id=run_id,
            working_srid=working_srid,
            bbox=bbox,
            limit=limit,
        )
        generated = self._list_generated(
            run_id=run_id,
            working_srid=working_srid,
            bbox=bbox,
            limit=limit,
        )
        combined = sorted(
            (*existing, *generated),
            key=lambda item: (0 if item.origin == "existing" else 1, item.id),
        )
        return combined[:limit]

    def list_demand_blocks(
        self,
        *,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
    ) -> list[InfrastructureDemandFeature]:
        return [
            InfrastructureDemandFeature(id=row.id, geometry=row.geometry, properties=row.properties)
            for row in SqlAlchemyVectorLayerRepository(self._session).list_owned_features(
                layer_id="generated.infrastructure_demand", owner_id=run_id,
                working_srid=working_srid, bbox=bbox, limit=limit,
            )
        ]

    def _list_existing(
        self,
        *,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
    ) -> list[InfrastructureFeature]:
        rows = SqlAlchemyVectorLayerRepository(self._session).list_owned_features(
            layer_id="run.existing_facilities", owner_id=run_id,
            working_srid=working_srid, bbox=bbox, limit=limit,
        )
        features: list[InfrastructureFeature] = []
        for row in rows:
            # The older infrastructure inspector expects source attributes flattened.
            properties = json_object_or_empty(row.properties["attributes"])
            properties.update({
                key: value for key, value in row.properties.items() if key != "attributes"
            })
            features.append(InfrastructureFeature(
                id=row.id, origin="existing", geometry=row.geometry, properties=properties,
            ))
        return features

    def _list_generated(
        self,
        *,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
    ) -> list[InfrastructureFeature]:
        return [
            InfrastructureFeature(
                id=row.id, origin="generated", geometry=row.geometry, properties=row.properties,
            )
            for row in SqlAlchemyVectorLayerRepository(self._session).list_owned_features(
                layer_id="generated.facilities", owner_id=run_id,
                working_srid=working_srid, bbox=bbox, limit=limit,
            )
        ]

    @staticmethod
    def _metrics_summary(
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        payload: dict[str, object],
    ) -> InfrastructureMetricsSummary:
        raw_metrics_value = payload.get("raw_metrics")
        if not isinstance(raw_metrics_value, list):
            raise ValueError("infrastructure raw_metrics must be an array")
        raw_metrics: list[InfrastructureRawMetricSummary] = []
        for index, raw_item in enumerate(raw_metrics_value):
            item = _mapping(
                raw_item,
                field_name=f"raw_metrics[{index}]",
            )
            age_value = item.get("age_coverage", [])
            if not isinstance(age_value, list):
                raise ValueError("age_coverage must be an array")
            age_coverage = tuple(
                InfrastructureAgeCoverageSummary(
                    demographic_group=_string(
                        age_item["demographic_group"],
                        field_name="demographic_group",
                    ),
                    population=_number(
                        age_item["population"],
                        field_name="population",
                    ),
                    covered_population=_number(
                        age_item["covered_population"],
                        field_name="covered_population",
                    ),
                    coverage_ratio=_number(
                        age_item["coverage_ratio"],
                        field_name="coverage_ratio",
                    ),
                )
                for age_item in (
                    _mapping(value, field_name="age_coverage item")
                    for value in age_value
                )
            )
            raw_metrics.append(
                InfrastructureRawMetricSummary(
                    metric_id=_string(
                        item.get("metric_id"),
                        field_name="metric_id",
                    ),
                    scalar_value=_optional_number(
                        item.get("scalar_value"),
                        field_name="scalar_value",
                    ),
                    age_coverage=age_coverage,
                )
            )

        diagnostics_raw = _mapping(
            payload.get("diagnostics"),
            field_name="diagnostics",
        )
        diagnostics = {
            str(key): _integer(value, field_name=f"diagnostics.{key}")
            for key, value in diagnostics_raw.items()
        }

        facility_payload = _mapping(
            payload.get("facility_accessibility"),
            field_name="facility_accessibility",
        )
        summaries: list[InfrastructureFacilityAccessibilitySummary] = []
        for origin in ("existing", "generated"):
            values = facility_payload.get(origin, [])
            if not isinstance(values, list):
                raise ValueError(
                    f"facility_accessibility.{origin} must be an array"
                )
            for index, raw_summary in enumerate(values):
                item = _mapping(
                    raw_summary,
                    field_name=f"facility_accessibility.{origin}[{index}]",
                )
                summaries.append(
                    InfrastructureFacilityAccessibilitySummary(
                        origin=cast(InfrastructureOrigin, origin),
                        infrastructure_type_code=_string(
                            item.get("infrastructure_type_code"),
                            field_name="infrastructure_type_code",
                        ),
                        max_network_distance_m=_number(
                            item.get("max_network_distance_m"),
                            field_name="max_network_distance_m",
                        ),
                        reachable_demand_count=_integer(
                            item.get("reachable_demand_count"),
                            field_name="reachable_demand_count",
                        ),
                        nearest_distance_m=_optional_number(
                            item.get("nearest_distance_m"),
                            field_name="nearest_distance_m",
                        ),
                        farthest_distance_m=_optional_number(
                            item.get("farthest_distance_m"),
                            field_name="farthest_distance_m",
                        ),
                        facility_id=_optional_string(
                            item.get("facility_id"),
                            field_name="facility_id",
                        ),
                        source_ref=_optional_string(
                            item.get("source_ref"),
                            field_name="source_ref",
                        ),
                        source_feature_id=_optional_string(
                            item.get("source_feature_id"),
                            field_name="source_feature_id",
                        ),
                        candidate_id=_optional_string(
                            item.get("candidate_id"),
                            field_name="candidate_id",
                        ),
                        acceptance_index=_optional_integer(
                            item.get("acceptance_index"),
                            field_name="acceptance_index",
                        ),
                        capacity=_optional_number(
                            item.get("capacity"),
                            field_name="capacity",
                        ),
                        network_snapshot_id=_optional_string(
                            item.get("network_snapshot_id"),
                            field_name="network_snapshot_id",
                        ),
                    )
                )

        return InfrastructureMetricsSummary(
            project_id=project_id,
            run_id=run_id,
            read_model_version=_string(
                payload.get("read_model_version"),
                field_name="read_model_version",
            ),
            scenario_version=_string(
                payload.get("scenario_version"),
                field_name="scenario_version",
            ),
            scenario_fingerprint=_string(
                payload.get("scenario_fingerprint"),
                field_name="scenario_fingerprint",
            ),
            raw_metrics=tuple(raw_metrics),
            diagnostics=diagnostics,
            facility_accessibility=tuple(summaries),
        )
