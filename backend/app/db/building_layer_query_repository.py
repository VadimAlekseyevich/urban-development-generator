from __future__ import annotations

import uuid
from typing import cast

from sqlalchemy import Table, func, select
from sqlalchemy.orm import Session

from backend.app.application.building_layers import (
    BuildingFeature,
    BuildingRunContext,
    BuildingRunSummary,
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

    def get_run_context(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> BuildingRunContext | None:
        row = run_context_row(self._session, project_id=project_id, run_id=run_id)
        if row is None:
            return None
        return BuildingRunContext(
            project_id=row["project_id"],
            run_id=row["id"],
            working_srid=row["working_srid"],
            status=row["status"],
        )

    def list_buildings(
        self,
        *,
        run_id: uuid.UUID,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
    ) -> list[BuildingFeature]:
        table = cast(Table, GeneratedBuilding.__table__)
        working_envelope = viewport_envelope(bbox, working_srid)
        geometry_geojson = viewport_geojson(table)
        statement = (
            select(
                table.c.id,
                table.c.attributes_json,
                table.c.building_key,
                table.c.source_id,
                table.c.block_id,
                table.c.parcel_id,
                table.c.zone_class,
                table.c.archetype,
                table.c.building_use,
                table.c.floors,
                table.c.footprint_area_m2,
                table.c.gfa_m2,
                geometry_geojson,
            )
            .where(
                table.c.run_id == run_id,
                table.c.geometry.op("&&")(working_envelope),
                func.ST_Intersects(table.c.geometry, working_envelope),
            )
            .order_by(table.c.id)
            .limit(limit)
        )
        rows = self._session.execute(statement).mappings().all()

        features: list[BuildingFeature] = []
        property_names = (
            "building_key",
            "source_id",
            "block_id",
            "parcel_id",
            "zone_class",
            "archetype",
            "building_use",
            "floors",
            "footprint_area_m2",
            "gfa_m2",
        )
        for row in rows:
            properties = json_object_or_empty(row["attributes_json"])
            for name in property_names:
                value = row[name]
                properties[name] = (
                    str(value) if isinstance(value, uuid.UUID) else value
                )
            features.append(
                BuildingFeature(
                    id=row["id"],
                    geometry=parse_geojson_geometry(
                        row["geometry_geojson"]
                    ),
                    properties=properties,
                )
            )
        return features
