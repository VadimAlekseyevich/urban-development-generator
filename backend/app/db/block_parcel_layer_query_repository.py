from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.application.block_parcel_layers import (
    BlockParcelRunSummary,
)
from backend.app.db.layer_queries import (
    project_exists,
    run_summary_rows,
)
from backend.app.models.generated_entity import GeneratedBlock, GeneratedParcel
from backend.app.models.generation_run import GenerationRun


class SqlAlchemyBlockParcelLayerQueryRepository:
    """PostGIS adapter for bounded generated block/parcel viewport reads."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        return project_exists(self._session, project_id)

    def list_runs(self, *, project_id: uuid.UUID) -> list[BlockParcelRunSummary]:
        block_count = (
            select(func.count())
            .select_from(GeneratedBlock)
            .where(GeneratedBlock.run_id == GenerationRun.id)
            .correlate(GenerationRun)
            .scalar_subquery()
        )
        parcel_count = (
            select(func.count())
            .select_from(GeneratedParcel)
            .where(GeneratedParcel.run_id == GenerationRun.id)
            .correlate(GenerationRun)
            .scalar_subquery()
        )
        rows = run_summary_rows(
            self._session, project_id,
            block_count.label("generated_block_count"),
            parcel_count.label("generated_parcel_count"),
        )
        return [
            BlockParcelRunSummary(
                id=row["id"],
                project_id=row["project_id"],
                status=row["status"],
                mode=row["mode"],
                seed=row["seed"],
                working_srid=row["working_srid"],
                generated_block_count=int(row["generated_block_count"] or 0),
                generated_parcel_count=int(row["generated_parcel_count"] or 0),
                created_at=row["created_at"],
                finished_at=row["finished_at"],
            )
            for row in rows
        ]
