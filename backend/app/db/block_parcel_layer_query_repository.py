from __future__ import annotations

import uuid
from typing import cast

from sqlalchemy import Table, func, select
from sqlalchemy.orm import Session

from backend.app.application.block_parcel_layers import (
    BlockParcelFeature,
    BlockParcelRunContext,
    BlockParcelRunSummary,
)
from backend.app.application.source_layers import SourceLayerBbox
from backend.app.db.geojson import json_object_or_empty, parse_geojson_geometry
from backend.app.db.layer_queries import (
    project_exists,
    run_context_row,
    run_summary_rows,
    viewport_envelope,
    viewport_geojson,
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

    def get_run_context(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> BlockParcelRunContext | None:
        row = run_context_row(self._session, project_id=project_id, run_id=run_id)
        if row is None:
            return None
        return BlockParcelRunContext(
            project_id=row["project_id"],
            run_id=row["id"],
            working_srid=row["working_srid"],
            status=row["status"],
        )

    def list_blocks(
        self,
        *,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
    ) -> list[BlockParcelFeature]:
        return self._list_features(
            table=cast(Table, GeneratedBlock.__table__),
            run_id=run_id,
            working_srid=working_srid,
            bbox=bbox,
            limit=limit,
            property_names=(
                "block_key",
                "zone_id",
                "area_m2",
                "association_status",
            ),
        )

    def list_parcels(
        self,
        *,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
    ) -> list[BlockParcelFeature]:
        return self._list_features(
            table=cast(Table, GeneratedParcel.__table__),
            run_id=run_id,
            working_srid=working_srid,
            bbox=bbox,
            limit=limit,
            property_names=(
                "parcel_key",
                "block_id",
                "zone_id",
                "area_m2",
                "buildable_area_m2",
                "frontage_m",
            ),
        )

    def _list_features(
        self,
        *,
        table: Table,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
        property_names: tuple[str, ...],
    ) -> list[BlockParcelFeature]:
        working_envelope = viewport_envelope(bbox, working_srid)
        geometry_geojson = viewport_geojson(table)
        columns = [
            table.c.id,
            table.c.attributes_json,
            geometry_geojson,
            *(table.c[name] for name in property_names),
        ]
        statement = (
            select(*columns)
            .where(
                table.c.run_id == run_id,
                table.c.geometry.op("&&")(working_envelope),
                func.ST_Intersects(table.c.geometry, working_envelope),
            )
            .order_by(table.c.id)
            .limit(limit)
        )
        rows = self._session.execute(statement).mappings().all()

        features: list[BlockParcelFeature] = []
        for row in rows:
            properties = json_object_or_empty(row["attributes_json"])
            for name in property_names:
                value = row[name]
                properties[name] = (
                    str(value) if isinstance(value, uuid.UUID) else value
                )
            features.append(
                BlockParcelFeature(
                    id=row["id"],
                    geometry=parse_geojson_geometry(row["geometry_geojson"]),
                    properties=properties,
                )
            )
        return features
