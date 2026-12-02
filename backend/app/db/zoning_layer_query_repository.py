from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.application.source_layers import SourceLayerBbox
from backend.app.application.zoning_layers import (
    GeneratedZoneFeature,
    ZoningRunContext,
    ZoningRunSummary,
)
from backend.app.db.layer_queries import (
    project_exists,
    run_context_row,
    run_summary_rows,
)
from backend.app.db.vector_layer_query_repository import SqlAlchemyVectorLayerRepository
from backend.app.models.generated_entity import GeneratedZone
from backend.app.models.generation_run import GenerationRun


class SqlAlchemyZoningLayerQueryRepository:
    """PostGIS adapter for run selection and bounded generated-zone map reads."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        return project_exists(self._session, project_id)

    def list_runs(self, *, project_id: uuid.UUID) -> list[ZoningRunSummary]:
        zone_count = (
            select(func.count())
            .select_from(GeneratedZone)
            .where(GeneratedZone.run_id == GenerationRun.id)
            .correlate(GenerationRun)
            .scalar_subquery()
        )
        rows = run_summary_rows(
            self._session, project_id,
            zone_count.label("zone_count"),
        )
        return [
            ZoningRunSummary(
                id=row["id"],
                project_id=row["project_id"],
                status=row["status"],
                mode=row["mode"],
                seed=row["seed"],
                working_srid=row["working_srid"],
                zone_count=int(row["zone_count"] or 0),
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
    ) -> ZoningRunContext | None:
        row = run_context_row(self._session, project_id=project_id, run_id=run_id)
        if row is None:
            return None
        return ZoningRunContext(
            project_id=row["project_id"],
            run_id=row["id"],
            working_srid=row["working_srid"],
            status=row["status"],
        )

    def list_generated_zones(
        self,
        *,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
    ) -> list[GeneratedZoneFeature]:
        return [
            GeneratedZoneFeature(id=row.id, geometry=row.geometry, properties=row.properties)
            for row in SqlAlchemyVectorLayerRepository(self._session).list_owned_features(
                layer_id="generated.zones", owner_id=run_id, working_srid=working_srid,
                bbox=bbox, limit=limit,
            )
        ]
