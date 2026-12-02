from __future__ import annotations

import math
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.application.demography_layers import (
    DemographyAgeGroupMetric,
    DemographyFeature,
    DemographyMetricsSummary,
    DemographyRunContext,
    DemographyRunSummary,
)
from backend.app.application.source_layers import SourceLayerBbox
from backend.app.db.geojson import json_object_or_empty
from backend.app.db.layer_queries import project_exists
from backend.app.db.vector_layer_query_repository import SqlAlchemyVectorLayerRepository
from backend.app.models.generation_run import GenerationRun


def _string(data: dict[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"demography metric {key} must be a non-empty string")
    return value


def _int(data: dict[str, object], key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"demography metric {key} must be a non-negative integer")
    return value


def _float(data: dict[str, object], key: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"demography metric {key} must be a finite number")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ValueError(f"demography metric {key} must be finite and non-negative")
    return number


def _age_groups(data: dict[str, object]) -> tuple[DemographyAgeGroupMetric, ...]:
    raw = data.get("age_groups")
    if not isinstance(raw, list):
        raise ValueError("demography age_groups must be an array")
    groups: list[DemographyAgeGroupMetric] = []
    for item in raw:
        group = json_object_or_empty(item)
        max_age_value = group.get("max_age")
        if max_age_value is not None and (
            isinstance(max_age_value, bool) or not isinstance(max_age_value, int)
        ):
            raise ValueError("demography age-group max_age must be integer or null")
        groups.append(
            DemographyAgeGroupMetric(
                code=_string(group, "code"),
                min_age=_int(group, "min_age"),
                max_age=max_age_value,
                residents=_int(group, "residents"),
                share=_float(group, "share"),
            )
        )
    return tuple(groups)


def _demography_payload(value: object) -> dict[str, object] | None:
    root = json_object_or_empty(value)
    payload = root.get("demography")
    if not isinstance(payload, dict):
        return None
    return {str(key): item for key, item in payload.items()}


class SqlAlchemyDemographyLayerQueryRepository:
    """PostGIS/JSONB adapter for S09-T10 demographic metrics and choropleth reads."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        return project_exists(self._session, project_id)

    def list_runs(self, *, project_id: uuid.UUID) -> list[DemographyRunSummary]:
        statement = (
            select(GenerationRun)
            .where(GenerationRun.project_id == project_id)
            .order_by(GenerationRun.created_at.desc(), GenerationRun.id.desc())
        )
        runs = self._session.scalars(statement).all()
        result: list[DemographyRunSummary] = []
        for run in runs:
            payload = _demography_payload(run.metrics_json)
            if payload is None:
                continue
            result.append(
                DemographyRunSummary(
                    id=run.id,
                    project_id=run.project_id,
                    status=run.status,
                    mode=run.mode,
                    seed=run.seed,
                    working_srid=run.working_srid,
                    block_count=_int(payload, "block_count"),
                    population=_int(payload, "population"),
                    population_density_per_km2=_float(
                        payload,
                        "population_density_per_km2",
                    ),
                    jobs_estimate=_float(payload, "jobs_estimate"),
                    created_at=run.created_at,
                    finished_at=run.finished_at,
                )
            )
        return result

    def get_run_context(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> DemographyRunContext | None:
        statement = select(GenerationRun).where(
            GenerationRun.id == run_id,
            GenerationRun.project_id == project_id,
        )
        run = self._session.scalars(statement).one_or_none()
        if run is None or _demography_payload(run.metrics_json) is None:
            return None
        return DemographyRunContext(
            project_id=run.project_id,
            run_id=run.id,
            working_srid=run.working_srid,
            status=run.status,
        )

    def get_metrics(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> DemographyMetricsSummary | None:
        statement = select(GenerationRun).where(
            GenerationRun.id == run_id,
            GenerationRun.project_id == project_id,
        )
        run = self._session.scalars(statement).one_or_none()
        if run is None:
            return None
        payload = _demography_payload(run.metrics_json)
        if payload is None:
            return None
        return DemographyMetricsSummary(
            project_id=project_id,
            run_id=run_id,
            scenario_version=_string(payload, "scenario_version"),
            scenario_fingerprint=_string(payload, "scenario_fingerprint"),
            employment_config_version=_string(
                payload,
                "employment_config_version",
            ),
            employment_config_fingerprint=_string(
                payload,
                "employment_config_fingerprint",
            ),
            block_count=_int(payload, "block_count"),
            area_m2=_float(payload, "area_m2"),
            population=_int(payload, "population"),
            population_density_per_km2=_float(
                payload,
                "population_density_per_km2",
            ),
            jobs_estimate=_float(payload, "jobs_estimate"),
            age_groups=_age_groups(payload),
        )

    def list_blocks(
        self,
        *,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
    ) -> list[DemographyFeature]:
        rows = SqlAlchemyVectorLayerRepository(self._session).list_owned_features(
            layer_id="generated.demography", owner_id=run_id,
            working_srid=working_srid, bbox=bbox, limit=limit,
        )
        result: list[DemographyFeature] = []
        for row in rows:
            demography = row.properties
            properties: dict[str, object] = {
                name: demography[name] for name in (
                    "block_key", "zone_id", "zone_class", "area_m2",
                )
            }
            properties.update({
                "population": _int(demography, "population"),
                "population_density_per_km2": _float(demography, "population_density_per_km2"),
                "jobs_estimate": _float(demography, "jobs_estimate"),
                "age_groups": [
                    {
                        "code": item.code, "min_age": item.min_age, "max_age": item.max_age,
                        "residents": item.residents, "share": item.share,
                    }
                    for item in _age_groups(demography)
                ],
            })
            result.append(DemographyFeature(
                id=row.id, geometry=row.geometry, properties=properties,
            ))
        return result
