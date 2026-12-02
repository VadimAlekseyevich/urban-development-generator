from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime

from backend.app.application.export_jobs import ExportArtifactSnapshot
from backend.app.application.layer_catalog import (
    CANONICAL_LAYER_DEFINITIONS,
    LayerDeliveryKind,
    LayerOwnerScope,
)
from core.urban_generator.domain import ArtifactStat

GEOPACKAGE_EXPORT_SCHEMA_VERSION = "geopackage-export-v1"
GEOPACKAGE_EXPORT_JOB_TYPE = "geopackage_export"
GEOPACKAGE_EXPORT_CONTENT_TYPE = "application/geopackage+sqlite3"
MAX_GEOPACKAGE_EXPORT_LAYERS = 15
DEFAULT_GEOPACKAGE_MAX_FEATURES_PER_LAYER = 100_000
MAX_GEOPACKAGE_FEATURES_PER_LAYER = 100_000
DEFAULT_GEOPACKAGE_MAX_TOTAL_FEATURES = 250_000
MAX_GEOPACKAGE_TOTAL_FEATURES = 500_000

_TABLE_BACKED_DEFINITIONS = tuple(
    definition
    for definition in CANONICAL_LAYER_DEFINITIONS
    if definition.delivery_kind is LayerDeliveryKind.BBOX_GEOJSON
    and definition.layer_id != "validation.violations"
)
_TABLE_BACKED_BY_ID = {
    definition.layer_id: definition for definition in _TABLE_BACKED_DEFINITIONS
}
_CANONICAL_ORDER = {
    definition.layer_id: index for index, definition in enumerate(_TABLE_BACKED_DEFINITIONS)
}


class GeoPackageExportError(ValueError):
    """Invalid canonical layer selection, owner or bounded export request."""


class GeoPackageExportNotFoundError(LookupError):
    """Project, owner, job or artifact does not exist in the requested scope."""


class GeoPackageExportConflictError(RuntimeError):
    """Persisted owner/job state is not exportable yet."""


@dataclass(frozen=True, slots=True)
class GeoPackageExportSpec:
    layer_ids: tuple[str, ...]
    dataset_version_id: uuid.UUID | None
    run_id: uuid.UUID | None
    bbox: tuple[float, float, float, float]
    max_features_per_layer: int = DEFAULT_GEOPACKAGE_MAX_FEATURES_PER_LAYER
    max_total_features: int = DEFAULT_GEOPACKAGE_MAX_TOTAL_FEATURES

    def __post_init__(self) -> None:
        if not isinstance(self.layer_ids, tuple):
            raise GeoPackageExportError("layer_ids must be an immutable tuple")
        if not 1 <= len(self.layer_ids) <= MAX_GEOPACKAGE_EXPORT_LAYERS:
            raise GeoPackageExportError(
                f"layer_ids must contain 1–{MAX_GEOPACKAGE_EXPORT_LAYERS} layers"
            )
        if any(not isinstance(layer_id, str) for layer_id in self.layer_ids):
            raise GeoPackageExportError("layer_ids must contain strings")
        if len(set(self.layer_ids)) != len(self.layer_ids):
            raise GeoPackageExportError("layer_ids must not contain duplicates")
        unknown = [layer_id for layer_id in self.layer_ids if layer_id not in _TABLE_BACKED_BY_ID]
        if unknown:
            raise GeoPackageExportError(
                "GeoPackage export supports only the 15 table-backed catalog layers"
            )

        canonical = tuple(sorted(self.layer_ids, key=_CANONICAL_ORDER.__getitem__))
        object.__setattr__(self, "layer_ids", canonical)

        needs_dataset = any(
            _TABLE_BACKED_BY_ID[layer_id].owner_scope is LayerOwnerScope.DATASET_VERSION
            for layer_id in canonical
        )
        needs_run = any(
            _TABLE_BACKED_BY_ID[layer_id].owner_scope is LayerOwnerScope.RUN
            for layer_id in canonical
        )
        if needs_dataset != isinstance(self.dataset_version_id, uuid.UUID):
            raise GeoPackageExportError(
                "dataset_version_id must be set exactly when source layers are selected"
            )
        if needs_run != isinstance(self.run_id, uuid.UUID):
            raise GeoPackageExportError(
                "run_id must be set exactly when run-owned layers are selected"
            )

        if (
            isinstance(self.max_features_per_layer, bool)
            or not isinstance(self.max_features_per_layer, int)
            or not 1
            <= self.max_features_per_layer
            <= MAX_GEOPACKAGE_FEATURES_PER_LAYER
        ):
            raise GeoPackageExportError(
                "max_features_per_layer must be "
                f"1–{MAX_GEOPACKAGE_FEATURES_PER_LAYER}"
            )
        if (
            isinstance(self.max_total_features, bool)
            or not isinstance(self.max_total_features, int)
            or not 1 <= self.max_total_features <= MAX_GEOPACKAGE_TOTAL_FEATURES
        ):
            raise GeoPackageExportError(
                f"max_total_features must be 1–{MAX_GEOPACKAGE_TOTAL_FEATURES}"
            )

        if not isinstance(self.bbox, tuple) or len(self.bbox) != 4:
            raise GeoPackageExportError("bbox must contain west,south,east,north")
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            for value in self.bbox
        ):
            raise GeoPackageExportError("bbox coordinates must be finite numbers")
        west, south, east, north = (float(value) for value in self.bbox)
        if not -180 <= west < east <= 180 or not -90 <= south < north <= 90:
            raise GeoPackageExportError(
                "bbox must be a valid non-wrapping EPSG:4326 extent"
            )
        object.__setattr__(self, "bbox", (west, south, east, north))

    @property
    def idempotency_key(self) -> str:
        payload = {
            "schema": GEOPACKAGE_EXPORT_SCHEMA_VERSION,
            "layer_ids": list(self.layer_ids),
            "dataset_version_id": (
                str(self.dataset_version_id) if self.dataset_version_id else None
            ),
            "run_id": str(self.run_id) if self.run_id else None,
            "bbox": list(self.bbox),
            "max_features_per_layer": self.max_features_per_layer,
            "max_total_features": self.max_total_features,
        }
        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")
        return "geopackage:" + hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class GeoPackageLayerCount:
    layer_id: str
    feature_count: int

    def __post_init__(self) -> None:
        if self.layer_id not in _TABLE_BACKED_BY_ID:
            raise GeoPackageExportError("layer count has unknown canonical layer")
        if (
            isinstance(self.feature_count, bool)
            or not isinstance(self.feature_count, int)
            or self.feature_count < 0
        ):
            raise GeoPackageExportError("feature_count must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class GeoPackageExportSnapshot:
    job_id: uuid.UUID
    project_id: uuid.UUID
    status: str
    attempt_count: int
    max_attempts: int
    layer_ids: tuple[str, ...]
    dataset_version_id: uuid.UUID | None
    run_id: uuid.UUID | None
    bbox: tuple[float, float, float, float]
    max_features_per_layer: int
    max_total_features: int
    artifact: ExportArtifactSnapshot | None
    layer_counts: tuple[GeoPackageLayerCount, ...] | None
    error_class: str | None
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    schema_version: str = GEOPACKAGE_EXPORT_SCHEMA_VERSION

    @property
    def total_feature_count(self) -> int | None:
        if self.layer_counts is None:
            return None
        return sum(value.feature_count for value in self.layer_counts)


@dataclass(frozen=True, slots=True)
class GeoPackageExportPipelineResult:
    artifact: ArtifactStat
    layer_counts: tuple[GeoPackageLayerCount, ...]

    @property
    def total_feature_count(self) -> int:
        return sum(value.feature_count for value in self.layer_counts)


def geopackage_export_filename(job_id: uuid.UUID) -> str:
    return f"urban-layers-{str(job_id)[:8]}.gpkg"


def geopackage_layer_name(layer_id: str) -> str:
    if layer_id not in _TABLE_BACKED_BY_ID:
        raise GeoPackageExportError("unknown table-backed layer")
    return layer_id.replace(".", "_")
