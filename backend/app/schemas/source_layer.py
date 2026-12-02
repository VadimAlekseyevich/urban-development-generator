import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ProjectBoundaryPropertiesResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    project_id: uuid.UUID
    working_srid: int = Field(gt=0)
    geojson_crs: Literal["EPSG:4326"]


class ProjectBoundaryGeoJSONResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    type: Literal["Feature"]
    id: uuid.UUID
    geometry: dict[str, Any] | None
    properties: ProjectBoundaryPropertiesResponse
