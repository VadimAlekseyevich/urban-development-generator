from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.application.road_layers import (
    GeneratedRoadFeature,
    RoadDiagnosticEdge,
    RoadRunContext,
    RoadRunSummary,
)
from backend.app.application.source_layers import SourceLayerBbox
from backend.app.db.geojson import json_object_or_empty
from backend.app.db.layer_queries import (
    project_exists,
    run_context_row,
    run_summary_rows,
)
from backend.app.db.vector_layer_query_repository import SqlAlchemyVectorLayerRepository
from backend.app.models.generated_entity import GeneratedRoad
from backend.app.models.generation_run import GenerationRun


def _text_attribute(attributes: dict[str, object], key: str, default: str = "unknown") -> str:
    value = attributes.get(key)
    return value if isinstance(value, str) and value else default


def _optional_text_attribute(attributes: dict[str, object], key: str) -> str | None:
    value = attributes.get(key)
    return value if isinstance(value, str) and value else None


def _float_attribute(attributes: dict[str, object], key: str) -> float:
    value = attributes.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


class SqlAlchemyRoadLayerQueryRepository:
    """PostGIS adapter for bounded generated-road reads and run diagnostics."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        return project_exists(self._session, project_id)

    def list_runs(self, *, project_id: uuid.UUID) -> list[RoadRunSummary]:
        road_count = (
            select(func.count())
            .select_from(GeneratedRoad)
            .where(GeneratedRoad.run_id == GenerationRun.id)
            .correlate(GenerationRun)
            .scalar_subquery()
        )
        rows = run_summary_rows(
            self._session, project_id,
            road_count.label("generated_road_count"),
        )
        return [
            RoadRunSummary(
                id=row["id"],
                project_id=row["project_id"],
                status=row["status"],
                mode=row["mode"],
                seed=row["seed"],
                working_srid=row["working_srid"],
                generated_road_count=int(row["generated_road_count"] or 0),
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
    ) -> RoadRunContext | None:
        row = run_context_row(self._session, project_id=project_id, run_id=run_id)
        if row is None:
            return None
        return RoadRunContext(
            project_id=row["project_id"],
            run_id=row["id"],
            working_srid=row["working_srid"],
            status=row["status"],
        )

    def list_generated_roads(
        self,
        *,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
    ) -> list[GeneratedRoadFeature]:
        return [
            GeneratedRoadFeature(id=row.id, geometry=row.geometry, properties=row.properties)
            for row in SqlAlchemyVectorLayerRepository(self._session).list_owned_features(
                layer_id="generated.roads", owner_id=run_id, working_srid=working_srid,
                bbox=bbox, limit=limit,
            )
        ]

    def list_diagnostic_edges(self, *, run_id: uuid.UUID) -> list[RoadDiagnosticEdge]:
        statement = (
            select(GeneratedRoad.attributes_json)
            .where(GeneratedRoad.run_id == run_id)
            .order_by(GeneratedRoad.id)
        )
        attributes_rows = self._session.scalars(statement).all()
        edges: list[RoadDiagnosticEdge] = []
        for raw_attributes in attributes_rows:
            attributes = json_object_or_empty(raw_attributes)
            edges.append(
                RoadDiagnosticEdge(
                    road_id=_text_attribute(attributes, "road_id", ""),
                    source_node_id=_optional_text_attribute(attributes, "source_node_id"),
                    target_node_id=_optional_text_attribute(attributes, "target_node_id"),
                    length_m=_float_attribute(attributes, "length_m"),
                    road_class=_text_attribute(attributes, "road_class"),
                    origin=_text_attribute(attributes, "origin"),
                )
            )
        return edges
