from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.application.geopackage_exports import (
    DEFAULT_GEOPACKAGE_MAX_FEATURES_PER_LAYER,
    DEFAULT_GEOPACKAGE_MAX_TOTAL_FEATURES,
    MAX_GEOPACKAGE_EXPORT_LAYERS,
    MAX_GEOPACKAGE_FEATURES_PER_LAYER,
    MAX_GEOPACKAGE_TOTAL_FEATURES,
)
from backend.app.schemas.export_job import ExportJobRead


class GeoPackageExportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layer_ids: tuple[str, ...] = Field(
        min_length=1,
        max_length=MAX_GEOPACKAGE_EXPORT_LAYERS,
    )
    dataset_version_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    bbox: tuple[float, float, float, float]
    max_features_per_layer: int = Field(
        default=DEFAULT_GEOPACKAGE_MAX_FEATURES_PER_LAYER,
        ge=1,
        le=MAX_GEOPACKAGE_FEATURES_PER_LAYER,
    )
    max_total_features: int = Field(
        default=DEFAULT_GEOPACKAGE_MAX_TOTAL_FEATURES,
        ge=1,
        le=MAX_GEOPACKAGE_TOTAL_FEATURES,
    )


class GeoPackageLayerCountRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    layer_id: str
    feature_count: int = Field(ge=0)


class GeoPackageExportRead(ExportJobRead):
    schema_version: Literal["geopackage-export-v1"]
    layer_ids: tuple[str, ...]
    max_features_per_layer: int = Field(
        ge=1,
        le=MAX_GEOPACKAGE_FEATURES_PER_LAYER,
    )
    max_total_features: int = Field(
        ge=1,
        le=MAX_GEOPACKAGE_TOTAL_FEATURES,
    )
    layer_counts: tuple[GeoPackageLayerCountRead, ...] | None
    total_feature_count: int | None = Field(default=None, ge=0)
