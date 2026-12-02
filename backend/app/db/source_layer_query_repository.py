from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.application.source_layers import (
    GEOJSON_CRS,
    GEOJSON_SRID,
    ProjectBoundaryFeature,
    ProjectBoundaryProperties,
    SourceLayerBbox,
    SourceLayerContext,
    SourceLayerFeature,
    SourceLayerName,
)
from backend.app.db.geojson import parse_geojson_geometry
from backend.app.db.vector_layer_query_repository import SqlAlchemyVectorLayerRepository
from backend.app.models.dataset import Dataset, DatasetVersion
from backend.app.models.project import Project


class SqlAlchemySourceLayerQueryRepository:
    """PostGIS adapter for bounded source-layer and project-boundary map reads."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_context(
        self,
        *,
        project_id: uuid.UUID,
        dataset_version_id: uuid.UUID,
    ) -> SourceLayerContext | None:
        statement = (
            select(Project.working_srid)
            .select_from(DatasetVersion)
            .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
            .join(Project, Project.id == Dataset.project_id)
            .where(
                DatasetVersion.id == dataset_version_id,
                Project.id == project_id,
            )
        )
        working_srid = self._session.scalar(statement)
        if working_srid is None:
            return None
        return SourceLayerContext(
            project_id=project_id,
            dataset_version_id=dataset_version_id,
            working_srid=working_srid,
        )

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

    def list_features(
        self,
        *,
        dataset_version_id: uuid.UUID,
        layer: SourceLayerName,
        working_srid: int,
        bbox: SourceLayerBbox,
        limit: int,
    ) -> list[SourceLayerFeature]:
        return [
            SourceLayerFeature(id=row.id, geometry=row.geometry, properties=row.properties)
            for row in SqlAlchemyVectorLayerRepository(self._session).list_owned_features(
                layer_id=f"source.{layer.value}", owner_id=dataset_version_id,
                working_srid=working_srid, bbox=bbox, limit=limit,
            )
        ]
