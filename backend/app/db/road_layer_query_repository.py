from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.application.road_layers import (
    RoadDiagnosticEdge,
    RoadRunContext,
)
from backend.app.db.geojson import json_object_or_empty
from backend.app.db.layer_queries import (
    run_context_row,
)
from backend.app.models.generated_entity import GeneratedRoad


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
