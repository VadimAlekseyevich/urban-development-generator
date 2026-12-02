from __future__ import annotations

import uuid
from typing import cast

from sqlalchemy import Table, func, select
from sqlalchemy.orm import Session

from backend.app.application.source_layers import SourceLayerBbox
from backend.app.application.zoning_layers import (
    GeneratedZoneFeature,
    ZoningRunContext,
    ZoningRunSummary,
)
from backend.app.db.geojson import parse_geojson_geometry
from backend.app.db.layer_queries import (
    project_exists,
    run_context_row,
    run_summary_rows,
    viewport_envelope,
    viewport_geojson,
)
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
        table = cast(Table, GeneratedZone.__table__)
        working_envelope = viewport_envelope(bbox, working_srid)
        geometry_geojson = viewport_geojson(table)
        statement = (
            select(
                table.c.id,
                table.c.zone_class,
                table.c.area_m2,
                table.c.attributes_json,
                table.c.diagnostics_json,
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
        features: list[GeneratedZoneFeature] = []
        for row in rows:
            attributes = row["attributes_json"]
            diagnostics = row["diagnostics_json"]
            features.append(
                GeneratedZoneFeature(
                    id=row["id"],
                    geometry=parse_geojson_geometry(row["geometry_geojson"]),
                    properties={
                        "zone_class": row["zone_class"],
                        "area_m2": float(row["area_m2"]),
                        "attributes": (
                            dict(attributes) if isinstance(attributes, dict) else {}
                        ),
                        "diagnostics": (
                            dict(diagnostics) if isinstance(diagnostics, dict) else {}
                        ),
                    },
                )
            )
        return features
