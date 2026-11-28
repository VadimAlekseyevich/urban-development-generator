"""Conservative vector refinement of an already noded road graph.

A* remains the route search. Junction coordinates and source roads are immutable
in this pass. A shortcut is accepted only within the raster and vector constraints
and with exactly the same pairwise intersections as the current graph.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import floor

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
    for row in range(r0, r1 + 1):
        for col in range(c0, c1 + 1):
            if suitability.valid_mask[row, col] and not suitability.hard_excluded_mask[row, col]:
                continue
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
