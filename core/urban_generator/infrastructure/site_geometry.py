from __future__ import annotations

import math
from dataclasses import dataclass, replace
from enum import StrEnum

from shapely.affinity import rotate
from shapely.geometry import GeometryCollection, MultiPolygon, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

from core.urban_generator.domain import require_working_crs
from core.urban_generator.infrastructure.candidates import (
    InfrastructureCandidateSiteResult,
    InfrastructureSiteCandidate,
)
from core.urban_generator.infrastructure.config import (
    InfrastructureCandidateSource,
    InfrastructureType,
)
from core.urban_generator.zoning import ZoneClass

DEFAULT_SITE_GEOMETRY_SEARCH_ITERATIONS = 64


class InfrastructureCandidateGeometryError(ValueError):
    """Raised when S10-T05 facility candidate geometry violates the contract."""


class InfrastructureCandidateGeometryKind(StrEnum):
    """How a generated facility candidate is spatially represented."""

    SITE = "site"
    HOST_BUILDING = "host_building"


@dataclass(frozen=True, slots=True)
class InfrastructureCandidateGeometry:
    """Generated facility geometry or an explicit host-building reference."""

    candidate_id: str
    infrastructure_type_code: str
    source_kind: InfrastructureCandidateSource
    source_id: str
    zone_class: ZoneClass
    working_srid: int
    anchor: Point
    kind: InfrastructureCandidateGeometryKind
    site_geometry: BaseGeometry | None = None
    site_area_m2: float | None = None
    host_building_id: str | None = None
    zone_id: str | None = None
    block_id: str | None = None
    school_building: BaseGeometry | None = None
    school_layout_version: str | None = None

    def __post_init__(self) -> None:
        _require_id("candidate_id", self.candidate_id)
        _require_id(
            "infrastructure_type_code",
            self.infrastructure_type_code,
        )
        if not isinstance(self.source_kind, InfrastructureCandidateSource):
            raise InfrastructureCandidateGeometryError(
                "source_kind must be InfrastructureCandidateSource"
            )
        _require_id("source_id", self.source_id)
        if not isinstance(self.zone_class, ZoneClass):
            raise InfrastructureCandidateGeometryError(
                "zone_class must be a ZoneClass"
            )
        require_working_crs(self.working_srid)
        if not isinstance(self.anchor, Point) or self.anchor.is_empty:
            raise InfrastructureCandidateGeometryError(
                "anchor must be a non-empty Point"
            )
        if self.anchor.has_z:
            raise InfrastructureCandidateGeometryError(
                "anchor must be 2D"
            )
        if not isinstance(self.kind, InfrastructureCandidateGeometryKind):
            raise InfrastructureCandidateGeometryError(
                "kind must be InfrastructureCandidateGeometryKind"
            )
        if self.zone_id is not None:
            _require_id("zone_id", self.zone_id)
        if self.block_id is not None:
            _require_id("block_id", self.block_id)

        if self.school_layout_version is not None and (
            self.school_building is None
            or self.school_layout_version not in ("conceptual-rectangle-v1", "conceptual-campus-v2")
        ):
            raise InfrastructureCandidateGeometryError("invalid school layout version")

        if self.kind is InfrastructureCandidateGeometryKind.SITE:
            if self.source_kind is InfrastructureCandidateSource.BUILDING:
                raise InfrastructureCandidateGeometryError(
                    "building candidate must use explicit host building"
                )
            if self.host_building_id is not None:
                raise InfrastructureCandidateGeometryError(
                    "site candidate must not set host_building_id"
                )
            if self.site_geometry is None or self.site_area_m2 is None:
                raise InfrastructureCandidateGeometryError(
                    "site candidate requires site_geometry and site_area_m2"
                )
            _require_polygonal_geometry("site_geometry", self.site_geometry)
            area = _require_positive_finite(
                "site_area_m2",
                self.site_area_m2,
            )
            if not math.isclose(
                area,
                float(self.site_geometry.area),
                rel_tol=1e-12,
                abs_tol=1e-6,
            ):
                raise InfrastructureCandidateGeometryError(
                    "site_area_m2 must match site_geometry area"
                )
            if not self.site_geometry.covers(self.anchor):
                raise InfrastructureCandidateGeometryError(
                    "site_geometry must cover candidate anchor"
                )
            object.__setattr__(self, "site_area_m2", area)
            if self.school_building is not None:
                _require_polygonal_geometry("school_building", self.school_building)
                if not self.site_geometry.covers(self.school_building):
                    raise InfrastructureCandidateGeometryError("school building must lie in site")
        else:
            if self.school_building is not None:
                raise InfrastructureCandidateGeometryError("host cannot have a new school building")
            if self.source_kind is not InfrastructureCandidateSource.BUILDING:
                raise InfrastructureCandidateGeometryError(
                    "host-building geometry requires building source"
                )
            if self.host_building_id != self.source_id:
                raise InfrastructureCandidateGeometryError(
                    "host_building_id must equal building source_id"
                )
            if self.site_geometry is not None or self.site_area_m2 is not None:
                raise InfrastructureCandidateGeometryError(
                    "host-building candidate must not duplicate site geometry"
                )


@dataclass(frozen=True, slots=True)
class InfrastructureCandidateGeometryDiagnostics:
    candidate_count: int
    polygon_site_count: int
    host_building_count: int
    clipped_site_count: int
    full_source_site_count: int

    def __post_init__(self) -> None:
        for field_name in (
            "candidate_count",
            "polygon_site_count",
            "host_building_count",
            "clipped_site_count",
            "full_source_site_count",
        ):
            _require_non_negative_int(field_name, getattr(self, field_name))
        if (
            self.polygon_site_count + self.host_building_count
            != self.candidate_count
        ):
            raise InfrastructureCandidateGeometryError(
                "site and host-building counts must equal candidate_count"
            )
        if (
            self.clipped_site_count + self.full_source_site_count
            != self.polygon_site_count
        ):
            raise InfrastructureCandidateGeometryError(
                "clipped and full-source counts must equal polygon_site_count"
            )


@dataclass(frozen=True, slots=True)
class InfrastructureCandidateGeometryResult:
    infrastructure_type_code: str
    working_srid: int
    candidates: tuple[InfrastructureCandidateGeometry, ...]
    diagnostics: InfrastructureCandidateGeometryDiagnostics

    def __post_init__(self) -> None:
        _require_id(
            "infrastructure_type_code",
            self.infrastructure_type_code,
        )
        require_working_crs(self.working_srid)
        if not isinstance(self.candidates, tuple):
            raise InfrastructureCandidateGeometryError(
                "candidates must be an immutable tuple"
            )
        if any(
            not isinstance(item, InfrastructureCandidateGeometry)
            for item in self.candidates
        ):
            raise InfrastructureCandidateGeometryError(
                "candidates must contain InfrastructureCandidateGeometry values"
            )
        ids = tuple(item.candidate_id for item in self.candidates)
        if ids != tuple(sorted(ids)) or len(ids) != len(set(ids)):
            raise InfrastructureCandidateGeometryError(
                "candidate geometries must be sorted and unique"
            )
        if any(
            item.infrastructure_type_code != self.infrastructure_type_code
            for item in self.candidates
        ):
            raise InfrastructureCandidateGeometryError(
                "candidate infrastructure type must match result"
            )
        if any(
            item.working_srid != self.working_srid
            for item in self.candidates
        ):
            raise InfrastructureCandidateGeometryError(
                "candidate working_srid must match result"
            )
        if not isinstance(
            self.diagnostics,
            InfrastructureCandidateGeometryDiagnostics,
        ):
            raise InfrastructureCandidateGeometryError(
                "diagnostics must be InfrastructureCandidateGeometryDiagnostics"
            )
        if self.diagnostics.candidate_count != len(self.candidates):
            raise InfrastructureCandidateGeometryError(
                "diagnostic candidate_count must match candidates"
            )


class InfrastructureCandidateGeometryBuilder:
    """Materialize polygon sites or explicit host-building refs from T04 candidates."""

    def __init__(
        self,
        *,
        search_iterations: int = DEFAULT_SITE_GEOMETRY_SEARCH_ITERATIONS,
    ) -> None:
        _require_positive_int("search_iterations", search_iterations)
        self.search_iterations = search_iterations

    def build(
        self,
        candidates: InfrastructureCandidateSiteResult,
        *,
        infrastructure_type: InfrastructureType,
        occupied: STRtree | None = None,
        design_school_buildings: bool = False,
        school_campus_layout: bool = False,
    ) -> InfrastructureCandidateGeometryResult:
        if not isinstance(candidates, InfrastructureCandidateSiteResult):
            raise InfrastructureCandidateGeometryError(
                "candidates must be InfrastructureCandidateSiteResult"
            )
        if not isinstance(infrastructure_type, InfrastructureType):
            raise InfrastructureCandidateGeometryError(
                "infrastructure_type must be InfrastructureType"
            )
        if candidates.infrastructure_type_code != infrastructure_type.code:
            raise InfrastructureCandidateGeometryError(
                "candidate result infrastructure type must match InfrastructureType"
            )

        output: list[InfrastructureCandidateGeometry] = []
        clipped_count = 0
        full_source_count = 0
        host_count = 0

        for candidate in candidates.candidates:
            if candidate.source_kind is InfrastructureCandidateSource.BUILDING:
                output.append(
                    self._host_building(candidate)
                )
                host_count += 1
                continue

            site, clipped = self._site_geometry(
                candidate,
                target_area_m2=infrastructure_type.target_site_area_m2,
            )
            # Preserve the original candidate whenever it is already clear.
            # If it is occupied, try one deterministic alternative in the same
            # source, without moving buildings or reducing the minimum site area.
            if occupied is not None and len(occupied.query(site, predicate="intersects")):
                free = _free_site_source(
                    candidate, occupied, infrastructure_type.minimum_site_area_m2,
                )
                if free is not None:
                    alternative, alternative_clipped = self._site_geometry(
                        free, target_area_m2=infrastructure_type.target_site_area_m2,
                    )
                    if (
                        alternative.area >= infrastructure_type.minimum_site_area_m2
                        and not len(occupied.query(alternative, predicate="intersects"))
                    ):
                        candidate, site, clipped = free, alternative, alternative_clipped
            school_building = None
            if design_school_buildings and infrastructure_type.code == "school.general":
                if school_campus_layout and (
                    site.area < infrastructure_type.minimum_site_area_m2
                    or (occupied is not None and len(occupied.query(site, predicate="intersects")))
                ):
                    continue
                school_building = (
                    _school_campus_building(site, infrastructure_type.capacity)
                    if school_campus_layout else _school_building(site)
                )
                if school_building is None:
                    continue
            output.append(
                InfrastructureCandidateGeometry(
                    candidate_id=candidate.candidate_id,
                    infrastructure_type_code=(
                        candidate.infrastructure_type_code
                    ),
                    source_kind=candidate.source_kind,
                    source_id=candidate.source_id,
                    zone_class=candidate.zone_class,
                    working_srid=candidate.working_srid,
                    anchor=candidate.anchor,
                    kind=InfrastructureCandidateGeometryKind.SITE,
                    site_geometry=site,
                    site_area_m2=float(site.area),
                    zone_id=candidate.zone_id,
                    block_id=candidate.block_id,
                    school_building=school_building,
                    school_layout_version=(
                        "conceptual-campus-v2" if school_campus_layout
                        else "conceptual-rectangle-v1"
                    ) if school_building is not None else None,
                )
            )
            if clipped:
                clipped_count += 1
            else:
                full_source_count += 1

        ordered = tuple(sorted(output, key=lambda item: item.candidate_id))
        return InfrastructureCandidateGeometryResult(
            infrastructure_type_code=infrastructure_type.code,
            working_srid=candidates.working_srid,
            candidates=ordered,
            diagnostics=InfrastructureCandidateGeometryDiagnostics(
                candidate_count=len(ordered),
                polygon_site_count=len(ordered) - host_count,
                host_building_count=host_count,
                clipped_site_count=clipped_count,
                full_source_site_count=full_source_count,
            ),
        )

    @staticmethod
    def _host_building(
        candidate: InfrastructureSiteCandidate,
    ) -> InfrastructureCandidateGeometry:
        return InfrastructureCandidateGeometry(
            candidate_id=candidate.candidate_id,
            infrastructure_type_code=candidate.infrastructure_type_code,
            source_kind=candidate.source_kind,
            source_id=candidate.source_id,
            zone_class=candidate.zone_class,
            working_srid=candidate.working_srid,
            anchor=candidate.anchor,
            kind=InfrastructureCandidateGeometryKind.HOST_BUILDING,
            host_building_id=candidate.source_id,
            zone_id=candidate.zone_id,
            block_id=candidate.block_id,
        )

    def _site_geometry(
        self,
        candidate: InfrastructureSiteCandidate,
        *,
        target_area_m2: float,
    ) -> tuple[BaseGeometry, bool]:
        source = candidate.source_geometry
        _require_polygonal_geometry("candidate source_geometry", source)
        source_area = float(source.area)
        target = min(
            _require_positive_finite(
                "target_site_area_m2",
                target_area_m2,
            ),
            source_area,
        )
        if math.isclose(
            target,
            source_area,
            rel_tol=1e-12,
            abs_tol=1e-6,
        ):
            return source, False

        anchor = candidate.anchor
        min_x, min_y, max_x, max_y = source.bounds
        high = max(
            abs(anchor.x - min_x),
            abs(anchor.x - max_x),
            abs(anchor.y - min_y),
            abs(anchor.y - max_y),
        )
        if not math.isfinite(high) or high <= 0.0:
            raise InfrastructureCandidateGeometryError(
                "candidate source bounds cannot define a site search window"
            )

        low = 0.0
        for _ in range(self.search_iterations):
            half = (low + high) / 2.0
            clipped = source.intersection(
                box(
                    anchor.x - half,
                    anchor.y - half,
                    anchor.x + half,
                    anchor.y + half,
                )
            )
            area = float(clipped.area)
            if area < target:
                low = half
            else:
                high = half

        site = _polygonal_part(
            source.intersection(
                box(
                    anchor.x - high,
                    anchor.y - high,
                    anchor.x + high,
                    anchor.y + high,
                )
            )
        )
        if not site.covers(anchor):
            raise InfrastructureCandidateGeometryError(
                "generated site must cover candidate anchor"
            )
        if not math.isclose(
            float(site.area),
            target,
            rel_tol=1e-6,
            abs_tol=1e-4,
        ):
            raise InfrastructureCandidateGeometryError(
                "generated site area did not converge to target area"
            )
        if not _site_within_source(source, site):
            raise InfrastructureCandidateGeometryError(
                "generated site must stay inside source geometry"
            )
        return site, True


def _school_building(site: BaseGeometry) -> Polygon | None:
    """Fit a conceptual school body inside the site, not a capacity certificate.

    Model dimensions and clearance are explicit non-normative assumptions.
    Prefer the longer axis of the site; sample bounded alternative centers.
    The remaining site stays open, without inventing a sports field.
    """
    inner = site.buffer(-3.0, join_style="mitre")
    if inner.is_empty:
        return None
    rectangle = site.minimum_rotated_rectangle
    if not isinstance(rectangle, Polygon):
        return None
    coords = list(rectangle.exterior.coords)
    sides = [
        (math.hypot(b[0] - a[0], b[1] - a[1]),
         math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180)
        for a, b in zip(coords, coords[1:], strict=False)
    ]
    angle = max(sides)[1]
    origin = (float(site.centroid.x), float(site.centroid.y))
    aligned = rotate(inner, -angle, origin=origin)
    x0, y0, x1, y1 = aligned.bounds
    point = aligned.representative_point()
    centers = [(point.x, point.y), (aligned.centroid.x, aligned.centroid.y)]
    centers += [
        (x0 + (x1 - x0) * x / 6, y0 + (y1 - y0) * y / 6)
        for x in range(1, 6) for y in range(1, 6)
    ]
    for length, depth in ((36, 18), (30, 16), (24, 14)):
        for width, height in ((length, depth), (depth, length)):
            for x, y in centers:
                candidate = box(x - width / 2, y - height / 2,
                                x + width / 2, y + height / 2)
                if not aligned.covers(candidate):
                    continue
                footprint = rotate(candidate, angle, origin=origin)
                if isinstance(footprint, Polygon) and inner.covers(footprint):
                    return footprint
    return None


def _school_campus_building(site: BaseGeometry, capacity: float) -> Polygon | None:
    """Conceptual two-storey school: 8 m2 gross floor area per place.

    Model assumptions only. A usable site must keep at least 55% open land,
    have a reasonably compact shape and fit the whole body with 3m clearance.
    No claimed compliance with school design regulations.
    """
    if not isinstance(site, Polygon) or site.interiors:
        return None
    rectangle = site.minimum_rotated_rectangle
    if not isinstance(rectangle, Polygon) or site.area < 0.65 * rectangle.area:
        return None
    coords = list(rectangle.exterior.coords)
    sides = [
        (math.hypot(b[0] - a[0], b[1] - a[1]),
         math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180)
        for a, b in zip(coords, coords[1:], strict=False)
    ]
    longest, angle = max(sides)
    shortest = min(length for length, _ in sides)
    if shortest < 35 or longest > 2.5 * shortest:
        return None
    inner = site.buffer(-3, join_style="mitre")
    if inner.is_empty:
        return None
    origin = (float(site.centroid.x), float(site.centroid.y))
    aligned = rotate(inner, -angle, origin=origin)
    x0, y0, x1, y1 = aligned.bounds
    point = aligned.representative_point()
    centers = [(point.x, point.y), (aligned.centroid.x, aligned.centroid.y)]
    centers += [
        (x0 + (x1 - x0) * x / 8, y0 + (y1 - y0) * y / 8)
        for x in range(1, 8) for y in range(1, 8)
    ]
    # Larger buildings need larger sites. No reduction of assumed floor area
    # per place just to make a candidate fit.
    required = capacity * 4
    maximum = site.area * 0.45
    for length, depth, wing in ((48, 32, 14), (42, 28, 14), (36, 24, 12)):
        for shape in ("L", "rectangle"):
            for width, height in ((length, depth), (depth, length)):
                for x, y in centers:
                    left, bottom = x - width / 2, y - height / 2
                    right, top = x + width / 2, y + height / 2
                    body: BaseGeometry = box(left, bottom, right, top)
                    if shape == "L":
                        body = body.difference(box(left + wing, bottom + wing, right, top))
                    if not required <= body.area <= maximum or not aligned.covers(body):
                        continue
                    footprint = rotate(body, angle, origin=origin)
                    if isinstance(footprint, Polygon) and inner.covers(footprint):
                        return footprint
    return None


def _free_site_source(
    candidate: InfrastructureSiteCandidate, occupied: STRtree, minimum_area: float,
) -> InfrastructureSiteCandidate | None:
    source = candidate.source_geometry
    # A centimetre of numerical clearance keeps the existing strict
    # intersects predicate from rejecting shared obstacle boundaries.
    # This is not a statutory building setback.
    indices = occupied.query(source, predicate="intersects")
    if not len(indices):
        return None
    obstacles = unary_union([occupied.geometries[index].buffer(0.01) for index in indices])
    free = source.difference(obstacles)
    if isinstance(free, Polygon):
        parts = (free,)
    elif isinstance(free, MultiPolygon):
        parts = tuple(free.geoms)
    else:
        return None
    eligible = [
        part for part in parts
        if not part.is_empty and part.is_valid and part.area >= minimum_area
    ]
    if not eligible:
        return None
    selected = min(eligible, key=lambda part: (-part.area, part.bounds, part.wkb))
    return replace(
        candidate, source_geometry=selected, available_area_m2=float(selected.area),
        anchor=selected.representative_point(),
    )


def _site_within_source(source: BaseGeometry, site: BaseGeometry) -> bool:
    # Overlay can round a boundary intersection a few ULPs outside the
    # original segment at projected UTM coordinates. Require both an absolute
    # sub-micrometre distance bound and a negligible exterior area; this is
    # numerical precision handling, not a planning setback or permission to
    # extend a site outside its source.
    return source.covers(site) or (
        source.buffer(1e-7).covers(site)
        and site.difference(source).area <= 1e-6
    )


def _polygonal_part(geometry: BaseGeometry) -> BaseGeometry:
    if isinstance(geometry, (Polygon, MultiPolygon)):
        _require_polygonal_geometry("generated site", geometry)
        return geometry
    if not isinstance(geometry, GeometryCollection):
        raise InfrastructureCandidateGeometryError(
            "generated site intersection is not polygonal"
        )

    polygons: list[Polygon] = []
    for item in geometry.geoms:
        if isinstance(item, Polygon):
            polygons.append(item)
        elif isinstance(item, MultiPolygon):
            polygons.extend(item.geoms)
    if not polygons:
        raise InfrastructureCandidateGeometryError(
            "generated site intersection has no polygonal area"
        )
    merged = unary_union(polygons)
    if not isinstance(merged, (Polygon, MultiPolygon)):
        raise InfrastructureCandidateGeometryError(
            "generated site polygon merge failed"
        )
    _require_polygonal_geometry("generated site", merged)
    return merged


def _require_polygonal_geometry(
    field_name: str,
    geometry: BaseGeometry,
) -> None:
    if not isinstance(geometry, (Polygon, MultiPolygon)):
        raise InfrastructureCandidateGeometryError(
            f"{field_name} must be Polygon or MultiPolygon"
        )
    if geometry.is_empty or not geometry.is_valid or geometry.has_z:
        raise InfrastructureCandidateGeometryError(
            f"{field_name} must be non-empty, valid and 2D"
        )
    area = float(geometry.area)
    if not math.isfinite(area) or area <= 0.0:
        raise InfrastructureCandidateGeometryError(
            f"{field_name} must have positive finite area"
        )


def _require_id(field_name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise InfrastructureCandidateGeometryError(
            f"{field_name} must be a non-empty string"
        )
    if "\n" in value or "\r" in value:
        raise InfrastructureCandidateGeometryError(
            f"{field_name} must not contain line breaks"
        )


def _require_positive_int(field_name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InfrastructureCandidateGeometryError(
            f"{field_name} must be a positive integer"
        )


def _require_non_negative_int(field_name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InfrastructureCandidateGeometryError(
            f"{field_name} must be a non-negative integer"
        )


def _require_positive_finite(
    field_name: str,
    value: int | float,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InfrastructureCandidateGeometryError(
            f"{field_name} must be a finite positive number"
        )
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise InfrastructureCandidateGeometryError(
            f"{field_name} must be a finite positive number"
        )
    return number
