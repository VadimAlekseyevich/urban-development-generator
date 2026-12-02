from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.application.geojson_exports import (
    DEFAULT_GEOJSON_EXPORT_MAX_FEATURES,
    MAX_GEOJSON_EXPORT_FEATURES,
)
from backend.app.schemas.export_job import ExportJobRead


class GeoJsonExportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layer_id: str = Field(min_length=1, max_length=128)
    dataset_version_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    bbox: tuple[float, float, float, float]
    max_features: int = Field(
        default=DEFAULT_GEOJSON_EXPORT_MAX_FEATURES,
        ge=1,
        le=MAX_GEOJSON_EXPORT_FEATURES,
    )


class GeoJsonExportRead(ExportJobRead):
    schema_version: Literal["geojson-export-v1"]
    layer_id: str
    max_features: int = Field(ge=1, le=MAX_GEOJSON_EXPORT_FEATURES)
    feature_count: int | None = Field(default=None, ge=0)
