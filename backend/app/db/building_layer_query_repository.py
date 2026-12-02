from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.application.building_layers import (
    BuildingRunSummary,
)
from backend.app.db.layer_queries import (
    project_exists,
    run_summary_rows,
)
from backend.app.models.generated_entity import GeneratedBuilding
from backend.app.models.generation_run import GenerationRun


class SqlAlchemyBuildingLayerQueryRepository:
    """PostGIS adapter for bounded generated-building viewport reads."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        return project_exists(self._session, project_id)

    def list_runs(self, *, project_id: uuid.UUID) -> list[BuildingRunSummary]:
        building_count = (
            select(func.count())
            .select_from(GeneratedBuilding)
            .where(GeneratedBuilding.run_id == GenerationRun.id)
            .correlate(GenerationRun)
            .scalar_subquery()
        )
        rows = run_summary_rows(
            self._session, project_id,
            building_count.label("generated_building_count"),
        )
        return [
            BuildingRunSummary(
                id=row["id"],
                project_id=row["project_id"],
                status=row["status"],
                mode=row["mode"],
                seed=row["seed"],
                working_srid=row["working_srid"],
                generated_building_count=int(
                    row["generated_building_count"] or 0
                ),
                created_at=row["created_at"],
                finished_at=row["finished_at"],
            )
            for row in rows
        ]
