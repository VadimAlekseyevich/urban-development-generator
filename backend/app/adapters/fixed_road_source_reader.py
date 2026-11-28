"""Bounded, project- and run-scoped source-road hydration for canonical RoadStage.

This is a source read adapter, not a second pipeline or a full GenerationInputResolver.
It consumes only immutable snapshot identities and returns typed fixed road inputs.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence

from geoalchemy2.shape import to_shape
from shapely.geometry import LineString, MultiLineString
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from backend.app.db.session import SessionLocal
from backend.app.models.dataset import Dataset, DatasetVersion
from backend.app.models.generation_run import (
    GenerationRun,
    generation_run_dataset_versions,
)
from backend.app.models.project import Project
from backend.app.models.source_layer import SourceRoad
from core.urban_generator.domain import SnapshotLayerRef, TerritorySnapshot
from core.urban_generator.roads import SemanticRoad
from core.urban_generator.stages import FixedRoadStageInput

DEFAULT_MAX_FIXED_ROADS = 5_000
MAX_FIXED_ROADS = 50_000


class FixedRoadSourceReadError(ValueError):
    """A run cannot safely resolve its fixed road inputs from persisted sources."""


def _source_version(ref: SnapshotLayerRef) -> tuple[uuid.UUID, int]:
    parts = ref.source_ref.split(":")
    if len(parts) != 3 or parts[0] != "dataset-version" or not parts[2].startswith("v"):
        raise FixedRoadSourceReadError(
            f"road layer has unsupported source reference: {ref.source_ref!r}"
        )
    try:
        version_id = uuid.UUID(parts[1])
        version_number = int(parts[2][1:])
    except (ValueError, TypeError) as exc:
        raise FixedRoadSourceReadError("road layer has invalid dataset-version identity") from exc
    if (
        str(version_id) != parts[1]
        or version_number <= 0
        or str(version_number) != parts[2][1:]
    ):
        raise FixedRoadSourceReadError("road layer identity must use canonical UUID/version")
    return version_id, version_number


class SqlAlchemyFixedRoadSourceReader:
    """Hydrate road semantics without reprojecting, truncating or mutating source rows.

    The run must reference a ready, same-project roads/OSM dataset version.
    Select boundary-intersecting roads and retain existing topology
    links outside the boundary when they join two selected source roads at
    shared same-grade vertices. No new roads or source database edits are made.
    Strict limits detect oversized input instead of silently sampling a city.
    """

    def __init__(
        self,
        *,
        session_factory: Callable[[], Session] = SessionLocal,
        max_roads: int = DEFAULT_MAX_FIXED_ROADS,
    ) -> None:
        if (
            isinstance(max_roads, bool)
            or not isinstance(max_roads, int)
            or not 1 <= max_roads <= MAX_FIXED_ROADS
        ):
            raise ValueError(f"max_roads must be an integer in 1..{MAX_FIXED_ROADS}")
        self._session_factory = session_factory
        self._max_roads = max_roads

    def read(self, *, snapshot: TerritorySnapshot) -> tuple[FixedRoadStageInput, ...]:
        if not isinstance(snapshot, TerritorySnapshot):
            raise TypeError("snapshot must be a TerritorySnapshot")
        if not snapshot.roads:
            return ()

        hydrated: list[FixedRoadStageInput] = []
        seen_versions: set[uuid.UUID] = set()
        with self._session_factory() as session:
            for ref in snapshot.roads:
                version_id, version_number = _source_version(ref)
                if version_id in seen_versions:
                    raise FixedRoadSourceReadError(
                        f"duplicate road dataset-version reference: {version_id}"
                    )
                seen_versions.add(version_id)
                authorized = session.scalar(
                    select(DatasetVersion.id)
                    .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
                    .join(
                        generation_run_dataset_versions,
                        generation_run_dataset_versions.c.dataset_version_id
                        == DatasetVersion.id,
                    )
                    .join(
                        GenerationRun,
                        GenerationRun.id == generation_run_dataset_versions.c.run_id,
                    )
                    .join(Project, Project.id == Dataset.project_id)
                    .where(
                        DatasetVersion.id == version_id,
                        DatasetVersion.version == version_number,
                        DatasetVersion.status == "ready",
                        Dataset.kind.in_(("roads", "osm")),
                        GenerationRun.id == snapshot.snapshot_id,
                        GenerationRun.project_id == snapshot.project.project_id,
                        GenerationRun.working_srid == snapshot.settings.working_srid,
                        Project.id == snapshot.project.project_id,
                        Project.working_srid == snapshot.settings.working_srid,
                        Project.boundary.is_not(None),
                    )
                )
                if authorized is None:
                    raise FixedRoadSourceReadError(
                        "road dataset version is missing, not ready, not linked to "
                        f"run or belongs to another project: {version_id}"
                    )

                remaining = self._max_roads - len(hydrated)
                rows = session.scalars(
                    select(SourceRoad)
                    .join(
                        DatasetVersion,
                        DatasetVersion.id == SourceRoad.dataset_version_id,
                    )
                    .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
                    .join(Project, Project.id == Dataset.project_id)
                    .where(
                        SourceRoad.dataset_version_id == version_id,
                        func.ST_Intersects(SourceRoad.geometry, Project.boundary),
                    )
                    .order_by(
                        SourceRoad.source_feature_id.asc().nulls_last(),
                        SourceRoad.id,
                    )
                    .limit(remaining + 1)
                ).all()
                if len(rows) > remaining:
                    raise FixedRoadSourceReadError(
                        f"fixed roads exceed configured limit {self._max_roads}"
                    )

                # The imported dataset may contain the continuation of roads
                # outside the AOI. A boundary-only feature filter breaks those
                # real connections. Read only exterior features touching a
                # selected feature, and retain their actual connecting parts.
                inner = aliased(SourceRoad)
                exterior = session.scalars(
                    select(SourceRoad)
                    .join(DatasetVersion, DatasetVersion.id == SourceRoad.dataset_version_id)
                    .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
                    .join(Project, Project.id == Dataset.project_id)
                    .where(
                        SourceRoad.dataset_version_id == version_id,
                        ~func.ST_Intersects(SourceRoad.geometry, Project.boundary),
                        select(1).select_from(inner).where(
                            inner.dataset_version_id == version_id,
                            func.ST_Intersects(inner.geometry, Project.boundary),
                            func.ST_Intersects(inner.geometry, SourceRoad.geometry),
                        ).correlate(SourceRoad, Project).exists(),
                    )
                    .order_by(SourceRoad.source_feature_id.asc().nulls_last(), SourceRoad.id)
                    .limit(remaining - len(rows) + 1)
                ).all()
                if len(rows) + len(exterior) > remaining:
                    raise FixedRoadSourceReadError(
                        "fixed roads and context candidates exceed "
                        f"configured limit {self._max_roads}"
                    )
                context = _external_connectors(rows, exterior)
                core_ids = {row.id for row in rows}
                for row in (*rows, *exterior):
                    if row.id not in core_ids and row.id not in context:
                        continue
                    if row.geometry.srid != snapshot.settings.working_srid:
                        raise FixedRoadSourceReadError(
                            f"source road {row.id} has incompatible metric SRID"
                        )
                    geometry = context.get(row.id)
                    if geometry is None:
                        geometry = to_shape(row.geometry)
                    if (
                        not isinstance(geometry, (LineString, MultiLineString))
                        or geometry.is_empty
                        or not geometry.is_valid
                        or geometry.length <= 0
                    ):
                        raise FixedRoadSourceReadError(
                            f"source road {row.id} has invalid line geometry"
                        )
                    hydrated.append(
                        FixedRoadStageInput(
                            road=SemanticRoad(
                                road_id=f"fixed:{version_id}:{row.source_feature_id or row.id}",
                                geometry=geometry,
                                layer=row.layer,
                                bridge=row.bridge,
                                tunnel=row.tunnel,
                            ),
                            existing_class=row.road_class,
                        )
                    )
        return tuple(hydrated)


def _external_connectors(
    core: Sequence[SourceRoad], exterior: Sequence[SourceRoad],
) -> dict[uuid.UUID, MultiLineString]:
    """Keep only existing exterior sublines between shared source vertices.

    An exterior road may meet a selected road at an intermediate vertex.
    Retain the exact coordinate sequence between contacts, not the dangling
    tails. Require same grade and two distinct selected roads; mere proximity
    or a crossing without a shared source vertex is insufficient.
    """
    vertices: dict[tuple[int, bool, bool, float, float], set[uuid.UUID]] = {}
    for row in core:
        geometry = to_shape(row.geometry)
        if isinstance(geometry, LineString):
            lines = (geometry,)
        elif isinstance(geometry, MultiLineString):
            lines = tuple(geometry.geoms)
        else:
            raise FixedRoadSourceReadError("source road must have line geometry")
        for line in lines:
            for x, y in line.coords:
                key = (row.layer, row.bridge, row.tunnel, x, y)
                vertices.setdefault(key, set()).add(row.id)

    result: dict[uuid.UUID, MultiLineString] = {}
    for row in exterior:
        geometry = to_shape(row.geometry)
        if isinstance(geometry, LineString):
            lines = (geometry,)
        elif isinstance(geometry, MultiLineString):
            lines = tuple(geometry.geoms)
        else:
            raise FixedRoadSourceReadError("source road must have line geometry")
        parts: list[LineString] = []
        for line in lines:
            coords = tuple(line.coords)
            contacts = [
                (i, vertices[(row.layer, row.bridge, row.tunnel, x, y)])
                for i, (x, y) in enumerate(coords)
                if (row.layer, row.bridge, row.tunnel, x, y) in vertices
            ]
            if len(contacts) < 2:
                continue
            first, first_roads = contacts[0]
            last, last_roads = contacts[-1]
            if not any(a != b for a in first_roads for b in last_roads):
                continue
            part = LineString(coords[first:last + 1])
            if not part.is_empty and part.is_valid and part.length > 0:
                parts.append(part)
        if parts:
            result[row.id] = MultiLineString(parts)
    return result
