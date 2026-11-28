"""Advisory geometry indicators for comparing road generation experiments.

These are descriptive centreline measures, not design standards, legal
clearance distances, or evidence that a nearby road can safely be deleted.
Only ground-level roads with known semantics are examined.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from math import atan2, cos, hypot, pi, radians

from shapely.geometry import LineString
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

from core.urban_generator.roads.road_graph import RoadGraph
from core.urban_generator.roads.semantic_noding import SemanticRoad

_MAX_SEGMENTS = 40_000
_MAX_NEIGHBORS = 500_000
_EPSILON = 1e-9
_PARALLEL_RADIUS_M = 10.0
_PARALLEL_ANGLE_DEG = 15.0
_ACUTE_ANGLE_DEG = 30.0


@dataclass(frozen=True, slots=True)
class RoadGeometryQuality:
    generated_ground_length_m: float
    near_parallel_source_m: float | None
    near_parallel_generated_m: float | None
    near_parallel_any_m: float | None
    exact_overlap_m: float | None
    generated_junction_count: int
    acute_generated_junction_count: int
    high_degree_generated_junction_count: int
    proximity_limit_reached: bool


@dataclass(frozen=True, slots=True)
class _Segment:
    line: LineString
    road_id: str
    is_source: bool
    direction: tuple[float, float]


def _near_lengths(segments: list[_Segment]) -> tuple[float, float, float, float] | None:
    if not segments:
        return 0.0, 0.0, 0.0, 0.0
    index = STRtree([segment.line for segment in segments])
    cutoff = cos(radians(_PARALLEL_ANGLE_DEG))
    totals = [0.0, 0.0, 0.0, 0.0]
    neighbors = 0
    for segment in segments:
        if segment.is_source:
            continue
        source: list[BaseGeometry] = []
        generated: list[BaseGeometry] = []
        exact: list[BaseGeometry] = []
        matches = index.query(segment.line, predicate="dwithin", distance=_PARALLEL_RADIUS_M)
        neighbors += len(matches)
        if neighbors > _MAX_NEIGHBORS:
            return None
        for i in sorted(int(value) for value in matches):
            other = segments[i]
            if segment.road_id == other.road_id:
                continue
            dot = abs(sum(a * b for a, b in zip(
                segment.direction, other.direction, strict=True,
            )))
            if dot + _EPSILON < cutoff:
                continue
            # Flat caps exclude mere proximity beyond the end of a street.
            part = segment.line.intersection(
                other.line.buffer(_PARALLEL_RADIUS_M, cap_style="flat"),
            )
            if part.length > _EPSILON:
                (source if other.is_source else generated).append(part)
            shared = segment.line.intersection(other.line)
            if shared.length > _EPSILON:
                exact.append(shared)
        # Union within each segment so multiple neighbors cannot inflate length.
        for i, parts in enumerate((source, generated, source + generated, exact)):
            if parts:
                totals[i] += min(segment.line.length, unary_union(parts).length)
    return totals[0], totals[1], totals[2], totals[3]


def measure_road_geometry(
    graph: RoadGraph, semantics: Mapping[str, SemanticRoad],
) -> RoadGeometryQuality:
    """Measure proximity and angles without altering graph or validation.

    Lengths count generated centreline metres, not pairwise overlap metres.
    Two generated parallel streets each contribute their own length.
    The two proximity categories can overlap; the combined measure is a union.
    Junction angles use the outgoing first nonzero segment and require degree
    >=3 with at least one generated arm. The source-only graph is not scored.
    If the proximity work cap is exceeded, lengths are unavailable, not zero.
    """
    segments: list[_Segment] = []
    headings: dict[str, list[tuple[float, bool]]] = defaultdict(list)
    generated_length = 0.0
    capped = False
    for edge in graph.edges:
        road = semantics.get(edge.road_id)
        if road is None or road.layer != 0 or road.bridge or road.tunnel:
            continue
        if not edge.is_source:
            generated_length += edge.geometry.length
        coords = tuple(edge.geometry.coords)
        directions: list[tuple[float, float]] = []
        for a, b in zip(coords, coords[1:], strict=False):
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = hypot(dx, dy)
            if length <= _EPSILON:
                continue
            direction = (dx / length, dy / length)
            directions.append(direction)
            if not capped:
                if len(segments) >= _MAX_SEGMENTS:
                    capped = True
                    segments.clear()
                else:
                    segments.append(_Segment(
                        LineString((a, b)), edge.road_id, edge.is_source, direction,
                    ))
        if directions:
            first, last = directions[0], directions[-1]
            headings[edge.source.node_id].append(
                (atan2(first[1], first[0]), not edge.is_source),
            )
            headings[edge.target.node_id].append(
                (atan2(-last[1], -last[0]), not edge.is_source),
            )
    junctions = acute = high_degree = 0
    for arms in headings.values():
        if len(arms) < 3 or not any(generated for _, generated in arms):
            continue
        junctions += 1
        high_degree += len(arms) > 4
        ordered = sorted(arms)
        adjacent = zip(ordered, ordered[1:] + ordered[:1], strict=True)
        if any(
            (first[1] or second[1])
            and (second[0] - first[0]) % (2 * pi) < radians(_ACUTE_ANGLE_DEG)
            for first, second in adjacent
        ):
            acute += 1
    lengths = None if capped else _near_lengths(segments)
    return RoadGeometryQuality(
        generated_ground_length_m=generated_length,
        near_parallel_source_m=lengths[0] if lengths is not None else None,
        near_parallel_generated_m=lengths[1] if lengths is not None else None,
        near_parallel_any_m=lengths[2] if lengths is not None else None,
        exact_overlap_m=lengths[3] if lengths is not None else None,
        generated_junction_count=junctions,
        acute_generated_junction_count=acute,
        high_degree_generated_junction_count=high_degree,
        proximity_limit_reached=lengths is None,
    )
