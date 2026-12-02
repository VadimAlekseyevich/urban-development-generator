from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.application.source_layers import (
    GEOJSON_CRS,
    GEOJSON_SRID,
    ProjectBoundaryFeature,
    ProjectBoundaryProperties,
)
from backend.app.db.geojson import parse_geojson_geometry
from backend.app.models.project import Project


class SqlAlchemySourceLayerQueryRepository:
    """PostGIS adapter for bounded source-layer and project-boundary map reads."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_project_boundary(
        self,
        *,
        project_id: uuid.UUID,
    ) -> ProjectBoundaryFeature | None:
        geometry_geojson = func.ST_AsGeoJSON(
            func.ST_Transform(Project.boundary, GEOJSON_SRID),
            9,
        ).label("geometry_geojson")
        statement = select(
            Project.id,
            Project.working_srid,
            geometry_geojson,
        ).where(Project.id == project_id)
        row = self._session.execute(statement).mappings().one_or_none()
        if row is None:
            return None

        raw_geometry = row["geometry_geojson"]
        geometry = None if raw_geometry is None else parse_geojson_geometry(raw_geometry)
        return ProjectBoundaryFeature(
            id=row["id"],
            geometry=geometry,
            properties=ProjectBoundaryProperties(
                project_id=row["id"],
                working_srid=row["working_srid"],
                geojson_crs=GEOJSON_CRS,
            ),
        )
