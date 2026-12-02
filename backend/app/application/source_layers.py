from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, Protocol

GEOJSON_SRID = 4326
GEOJSON_CRS: Literal["EPSG:4326"] = "EPSG:4326"


class SourceLayerName(StrEnum):
    ROADS = "roads"
    BUILDINGS = "buildings"
    LANDUSE = "landuse"
    WATER = "water"
    FACILITIES = "facilities"
    CONSTRAINTS = "constraints"


class SourceLayerQueryError(ValueError):
    """Raised when a source-layer viewport query violates the public contract."""


class SourceLayerProjectNotFoundError(LookupError):
    """Raised when a project boundary is requested for an unknown project."""

    def __init__(self, project_id: uuid.UUID) -> None:
        self.project_id = project_id
        super().__init__(f"project {project_id} was not found")


@dataclass(frozen=True, slots=True)
class SourceLayerBbox:
    """WGS84 viewport bounds used by the GeoJSON source-layer API."""

    west: float
    south: float
    east: float
    north: float

    def __post_init__(self) -> None:
        coordinates = (self.west, self.south, self.east, self.north)
        if not all(math.isfinite(value) for value in coordinates):
            raise SourceLayerQueryError("bbox coordinates must be finite")
        if not (-180.0 <= self.west < self.east <= 180.0):
            raise SourceLayerQueryError(
                "bbox longitude must satisfy -180 <= west < east <= 180"
            )
        if not (-90.0 <= self.south < self.north <= 90.0):
            raise SourceLayerQueryError(
                "bbox latitude must satisfy -90 <= south < north <= 90"
            )

    @classmethod
    def parse(cls, value: str) -> SourceLayerBbox:
        if not isinstance(value, str):
            raise SourceLayerQueryError("bbox must be a comma-separated string")
        parts = [part.strip() for part in value.split(",")]
        if len(parts) != 4 or any(not part for part in parts):
            raise SourceLayerQueryError(
                "bbox must contain west,south,east,north in EPSG:4326"
            )
        try:
            values = [float(part) for part in parts]
        except ValueError as exc:
            raise SourceLayerQueryError("bbox coordinates must be numbers") from exc
        return cls(values[0], values[1], values[2], values[3])

    @property
    def tuple(self) -> tuple[float, float, float, float]:
        return (self.west, self.south, self.east, self.north)


@dataclass(frozen=True, slots=True)
class ProjectBoundaryProperties:
    project_id: uuid.UUID
    working_srid: int
    geojson_crs: Literal["EPSG:4326"] = GEOJSON_CRS


@dataclass(frozen=True, slots=True)
class ProjectBoundaryFeature:
    id: uuid.UUID
    geometry: dict[str, object] | None
    properties: ProjectBoundaryProperties
    type: Literal["Feature"] = field(init=False, default="Feature")


class SourceLayerQueryRepository(Protocol):
    """Read-only persistence port for source-layer map reads."""

    def get_project_boundary(
        self,
        *,
        project_id: uuid.UUID,
    ) -> ProjectBoundaryFeature | None:
        ...

class SourceLayerQueryService:
    """Validate map requests and keep HTTP independent from spatial SQL."""

    def __init__(self, repository: SourceLayerQueryRepository) -> None:
        self._repository = repository

    def get_project_boundary(self, *, project_id: uuid.UUID) -> ProjectBoundaryFeature:
        boundary = self._repository.get_project_boundary(project_id=project_id)
        if boundary is None:
            raise SourceLayerProjectNotFoundError(project_id)
        return boundary
