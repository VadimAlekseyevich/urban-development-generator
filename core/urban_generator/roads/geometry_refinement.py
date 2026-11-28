"""Conservative vector refinement of an already noded road graph.

A* remains the route search. Junction coordinates and source roads are immutable
in this pass. A shortcut is accepted only within the raster and vector constraints
and with exactly the same pairwise intersections as the current graph.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import floor, hypot

import numpy as np
from shapely.geometry import LineString, box
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from core.urban_generator.roads.road_graph import RoadGraph, RoadGraphEdge, _build_diagnostics
from core.urban_generator.roads.semantic_noding import SemanticRoad
from core.urban_generator.suitability import WeightedSuitabilityResult

# Bound the per-edge raster check. Large edges retain their original geometry.
_MAX_CHECK_CELLS = 16_384


@dataclass(frozen=True, slots=True)
class RoadGeometryRefinement:
    graph: RoadGraph
    simplified_edges: int = 0
    removed_vertices: int = 0
    duplicate_edges: int = 0
    rejected_constraints: int = 0
    rejected_intersections: int = 0


def _grade(road: SemanticRoad) -> tuple[int, bool, bool]:
    return road.layer, road.bridge, road.tunnel


def _deduplicate(
    edges: tuple[RoadGraphEdge, ...],
    semantics: dict[str, SemanticRoad],
) -> tuple[RoadGraphEdge, ...]:
    # Same endpoints AND same geometric locus, not merely close parallel roads.
    # Preserve all fixed/source records and prefer one over a generated duplicate.
    groups: dict[tuple[str, str, tuple[int, bool, bool]], list[RoadGraphEdge]] = {}
    retained: list[RoadGraphEdge] = []
    for edge in sorted(edges, key=lambda item: (not item.is_source, item.edge_id)):
        endpoints = sorted((edge.source.node_id, edge.target.node_id))
        key = (endpoints[0], endpoints[1], _grade(semantics[edge.road_id]))
        peers = groups.setdefault(key, [])
        if not edge.is_source and any(edge.geometry.equals(peer.geometry) for peer in peers):
            continue
        peers.append(edge)
        retained.append(edge)
    return tuple(sorted(retained, key=lambda item: item.edge_id))


def _within_valid_cells(
    candidate: LineString, suitability: WeightedSuitabilityResult,
) -> bool:
    grid = suitability.grid
    west, south, east, north = grid.bounds
    x0, y0, x1, y1 = candidate.bounds
    if x0 < west or y0 < south or x1 > east or y1 > north:
        return False
    dx, dy = grid.cell_width_m, grid.cell_height_m
    # Include neighboring cells at exact grid boundaries, even for a corner touch.
    c0 = max(0, floor((x0 - west) / dx) - 1)
    c1 = min(grid.width - 1, floor((x1 - west) / dx) + 1)
    r0 = max(0, floor((north - y1) / dy) - 1)
    r1 = min(grid.height - 1, floor((north - y0) / dy) + 1)
    if (c1 - c0 + 1) * (r1 - r0 + 1) > _MAX_CHECK_CELLS:
        return False
    invalid = (
        ~suitability.valid_mask[r0:r1 + 1, c0:c1 + 1]
        | suitability.hard_excluded_mask[r0:r1 + 1, c0:c1 + 1]
    )
    for local_row, local_col in np.argwhere(invalid):
        row, col = r0 + int(local_row), c0 + int(local_col)
        left, top = west + col * dx, north - row * dy
        if candidate.intersects(box(left, top - dy, left + dx, top)):
            return False
    return True


def refine_road_geometry(
    graph: RoadGraph,
    *,
    suitability: WeightedSuitabilityResult,
    forbidden: tuple[BaseGeometry, ...],
    semantics: dict[str, SemanticRoad],
    cell_fraction: float,
) -> RoadGeometryRefinement:
    if cell_fraction <= 0 or not graph.edges:
        return RoadGeometryRefinement(graph)
    edges = _deduplicate(graph.edges, semantics)
    duplicates = len(graph.edges) - len(edges)
    original = tuple(edge.geometry for edge in edges)
    current = list(edges)
    index = STRtree(original)
    obstacles = STRtree(forbidden)
    tolerance = cell_fraction * min(
        suitability.grid.cell_width_m, suitability.grid.cell_height_m,
    )
    simplified = removed_vertices = rejected_constraints = rejected_intersections = 0
    for i, edge in enumerate(edges):
        old = edge.geometry
        if edge.is_source or len(old.coords) <= 2 or not old.is_simple:
            continue
        candidate = old.simplify(tolerance, preserve_topology=False)
        if (
            not isinstance(candidate, LineString)
            or candidate.is_empty or not candidate.is_valid or not candidate.is_simple
            or len(candidate.coords) >= len(old.coords)
            or candidate.coords[0] != old.coords[0]
            or candidate.coords[-1] != old.coords[-1]
            or candidate.length > old.length
        ):
            continue
        if (
            not _within_valid_cells(candidate, suitability)
            or len(obstacles.query(candidate, predicate="intersects"))
        ):
            rejected_constraints += 1
            continue
        # Douglas-Peucker only selects original vertices. Every accepted geometry
        # remains inside its original bounding box, so the static index is safe
        # even when a preceding edge has already been shortened.
        neighbors = index.query(old.envelope)
        if any(
            not old.intersection(current[j].geometry).equals(
                candidate.intersection(current[j].geometry)
            )
            for raw in neighbors
            if (j := int(raw)) != i
        ):
            rejected_intersections += 1
            continue
        current[i] = replace(edge, geometry=candidate, length_m=float(candidate.length))
        simplified += 1
        removed_vertices += len(old.coords) - len(candidate.coords)

    result = tuple(current)
    refined = replace(graph, edges=result, diagnostics=_build_diagnostics(graph.nodes, result))
    return RoadGeometryRefinement(
        refined, simplified, removed_vertices, duplicates,
        rejected_constraints, rejected_intersections,
    )


# Bound the number of candidate chords per route, independently of A* limits.
_MAX_SHORTCUT_CHECKS = 4096


@dataclass(frozen=True, slots=True)
class RouteStraightening:
    roads: tuple[SemanticRoad, ...]
    changed_routes: int
    removed_vertices: int
    original_length_m: float
    refined_length_m: float


def _segment_cost(
    a: tuple[float, float],
    b: tuple[float, float],
    suitability: WeightedSuitabilityResult,
    weight: float,
) -> float:
    """Integrate the existing suitability penalty along a straight segment.

    Split at raster boundaries and evaluate each interval inside one cell.
    For a segment on a cell boundary use the less favorable adjacent score.
    This avoids a shortcut exploiting the raster tie-breaking convention.
    """
    grid = suitability.grid
    west, south, east, north = grid.bounds
    dx, dy = grid.cell_width_m, grid.cell_height_m
    x0, y0 = a
    x1, y1 = b
    length = hypot(x1 - x0, y1 - y0)
    if not length:
        return 0.0
    if not (
        west <= min(x0, x1) <= max(x0, x1) <= east
        and south <= min(y0, y1) <= max(y0, y1) <= north
    ):
        return float("inf")
    ts = {0.0, 1.0}
    for start, end, origin, step in (
        (x0, x1, west, dx), (y0, y1, south, dy),
    ):
        if start == end:
            continue
        first = floor((min(start, end) - origin) / step) + 1
        last = floor((max(start, end) - origin) / step)
        for index in range(first, last + 1):
            fraction = (origin + index * step - start) / (end - start)
            if 0 < fraction < 1:
                ts.add(fraction)
    points = sorted(ts)
    cost = 0.0
    for left, right in zip(points, points[1:], strict=False):
        middle = (left + right) / 2
        x = x0 + middle * (x1 - x0)
        y = y0 + middle * (y1 - y0)
        col_pos, row_pos = (x - west) / dx, (north - y) / dy
        cols = {min(grid.width - 1, max(0, floor(col_pos)))}
        rows = {min(grid.height - 1, max(0, floor(row_pos)))}
        if abs(col_pos - round(col_pos)) <= 1e-9 and 0 < round(col_pos) < grid.width:
            cols.update((round(col_pos) - 1, round(col_pos)))
        if abs(row_pos - round(row_pos)) <= 1e-9 and 0 < round(row_pos) < grid.height:
            rows.update((round(row_pos) - 1, round(row_pos)))
        score = min(float(suitability.scores[row, col]) for row in rows for col in cols)
        cost += (right - left) * length * (1 + weight * (1 - score))
    return cost


def _straighten_line(
    line: LineString,
    suitability: WeightedSuitabilityResult,
    obstacles: STRtree,
    weight: float,
) -> LineString:
    if len(line.coords) <= 2 or not line.is_simple:
        return line
    coords = tuple((float(x), float(y)) for x, y in line.coords)
    prefix = [0.0]
    for a, b in zip(coords, coords[1:], strict=False):
        prefix.append(prefix[-1] + _segment_cost(a, b, suitability, weight))
    if prefix[-1] == float("inf"):
        return line
    chosen = [coords[0]]
    i = checks = 0
    while i < len(coords) - 1:
        next_index = i + 1
        # Prefer the farthest safe visible point, not a distance-only
        # simplification tolerance. Try shorter chords around obstacles.
        for j in range(len(coords) - 1, i + 1, -1):
            if checks >= _MAX_SHORTCUT_CHECKS:
                break
            checks += 1
            chord = LineString((coords[i], coords[j]))
            if (
                chord.length <= 0
                or not _within_valid_cells(chord, suitability)
                or len(obstacles.query(chord, predicate="intersects"))
            ):
                continue
            cost = _segment_cost(coords[i], coords[j], suitability, weight)
            original_cost = prefix[j] - prefix[i]
            if cost <= original_cost + 1e-9 * max(1.0, original_cost):
                next_index = j
                break
        chosen.append(coords[next_index])
        i = next_index
    candidate = LineString(chosen)
    if (
        not candidate.is_valid or not candidate.is_simple
        or candidate.length > line.length
        or len(candidate.coords) >= len(line.coords)
    ):
        return line
    return candidate


def straighten_generated_routes(
    roads: tuple[SemanticRoad, ...],
    *,
    suitability: WeightedSuitabilityResult,
    forbidden: tuple[BaseGeometry, ...],
    suitability_penalty_weight: float,
) -> RouteStraightening:
    """Straighten complete generated routes before semantic junction creation.

    Existing roads are not supplied here. A* endpoints remain fixed; interior
    junctions are recomputed later by the canonical semantic noder.
    """
    index = STRtree(forbidden)
    output: list[SemanticRoad] = []
    changed = removed = 0
    before = after = 0.0
    for road in roads:
        line = road.geometry
        before += line.length
        if isinstance(line, LineString):
            refined = _straighten_line(line, suitability, index, suitability_penalty_weight)
            if refined is not line:
                changed += 1
                removed += len(line.coords) - len(refined.coords)
                road = replace(road, geometry=refined)
        after += road.geometry.length
        output.append(road)
    return RouteStraightening(tuple(output), changed, removed, before, after)
