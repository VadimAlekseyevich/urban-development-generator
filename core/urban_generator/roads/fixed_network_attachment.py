from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from heapq import nsmallest
from math import ceil, floor, hypot, isfinite

import numpy as np
from scipy.ndimage import label
from shapely.geometry import LineString, MultiPoint, Point
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from core.urban_generator.domain import NetworkPoint
from core.urban_generator.roads.candidate_anchors import CandidateRoadAnchor
from core.urban_generator.roads.geometry_refinement import _segment_cost, _within_valid_cells
from core.urban_generator.roads.least_cost_connector import (
    LeastCostConnectionStatus,
    LeastCostConnector,
    LeastCostConnectorPolicy,
)
from core.urban_generator.roads.road_graph import RoadGraph, RoadGraphEdge
from core.urban_generator.roads.spatial_snapping import (
    DEFAULT_MAX_SNAP_TARGETS,
    SpatialSnapIndex,
    SpatialSnapTarget,
)
from core.urban_generator.suitability import HardExclusionMask, WeightedSuitabilityResult
from core.urban_generator.zoning import ZoneClass

# Keep fallback routing bounded even on dense imported road networks.
_MAX_ROUTE_ATTEMPTS = 8
# Experimental continuation preference, not a street design standard.
_EXTENSION_MAX_M = 40.0
_EXTENSION_DISTANCE_FACTOR = 1.25
_EXTENSION_MIN_COSINE = 0.8660254037844386  # 30 degrees


class FixedNetworkAttachmentError(ValueError):
    """Raised when generated road components cannot be attached under the bounded contract."""


class FixedNetworkAttachmentStatus(StrEnum):
    CONNECTED = "CONNECTED"
    ALREADY_CONNECTED = "ALREADY_CONNECTED"
    NO_FIXED_NODE_IN_RANGE = "NO_FIXED_NODE_IN_RANGE"
    NO_PATH = "NO_PATH"
    SEARCH_LIMIT_REACHED = "SEARCH_LIMIT_REACHED"


@dataclass(frozen=True, slots=True)
class FixedNetworkAttachmentPolicy:
    max_distance_m: float
    max_attachments: int = 64
    max_fixed_nodes: int = DEFAULT_MAX_SNAP_TARGETS
    prefer_street_extensions: bool = False
    prefer_aligned_component_gaps: bool = False

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_distance_m, bool)
            or not isinstance(self.max_distance_m, (int, float))
            or not isfinite(self.max_distance_m)
            or self.max_distance_m < 0.0
        ):
            raise FixedNetworkAttachmentError(
                "max_distance_m must be a finite non-negative number"
            )
        if not isinstance(self.prefer_street_extensions, bool):
            raise FixedNetworkAttachmentError("prefer_street_extensions must be bool")
        if not isinstance(self.prefer_aligned_component_gaps, bool):
            raise FixedNetworkAttachmentError("prefer_aligned_component_gaps must be bool")
        for field_name in ("max_attachments", "max_fixed_nodes"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise FixedNetworkAttachmentError(
                    f"{field_name} must be a positive integer"
                )


@dataclass(frozen=True, slots=True)
class FixedNetworkAttachment:
    component_index: int
    component_anchor_ids: tuple[str, ...]
    selected_anchor_id: str
    fixed_node_id: str | None
    status: FixedNetworkAttachmentStatus
    geometry: LineString | None
    length_m: float | None
    visited_cell_count: int
    is_street_extension: bool = False

    @property
    def attached(self) -> bool:
        return self.status in {
            FixedNetworkAttachmentStatus.CONNECTED,
            FixedNetworkAttachmentStatus.ALREADY_CONNECTED,
        }


@dataclass(frozen=True, slots=True)
class FixedNetworkAttachmentDiagnostics:
    component_count: int
    attached_component_count: int
    already_connected_count: int
    no_fixed_node_count: int
    no_path_count: int
    search_limit_reached_count: int
    valid_fixed_node_count: int
    routed_attachment_count: int
    visited_cell_count: int
    street_extension_count: int = 0


@dataclass(frozen=True, slots=True)
class FixedNetworkAttachmentResult:
    attachments: tuple[FixedNetworkAttachment, ...]
    diagnostics: FixedNetworkAttachmentDiagnostics

    @property
    def complete(self) -> bool:
        return self.diagnostics.attached_component_count == self.diagnostics.component_count

    @property
    def generated_geometries(self) -> tuple[tuple[str, LineString], ...]:
        return tuple(
            (
                f"generated:fixed_attachment:{attachment.component_index:04d}",
                attachment.geometry,
            )
            for attachment in self.attachments
            if attachment.geometry is not None and attachment.attached
        )


@dataclass(frozen=True, slots=True)
class _FixedTarget:
    node_id: str
    point: NetworkPoint
    raster_row: int
    raster_col: int
    cell_center: NetworkPoint


class FixedNetworkAttachmentConnector:
    """Attach every generated anchor component to the existing fixed road graph.

    Nearby fixed nodes are discovered through SpatialSnapIndex. Try the closest pairs in
    deterministic order, with a bounded fallback when an obstacle makes a pair unreachable.
    Routing uses the existing least-cost connector and the valid cell containing the fixed node.
    A final segment from that cell center to the exact fixed node stays inside that raster cell,
    making final semantic noding connect generated geometry to the fixed graph exactly.
    """

    def __init__(
        self,
        *,
        policy: FixedNetworkAttachmentPolicy,
        pair_connector: LeastCostConnector | None = None,
    ) -> None:
        if not isinstance(policy, FixedNetworkAttachmentPolicy):
            raise FixedNetworkAttachmentError(
                "policy must be a FixedNetworkAttachmentPolicy"
            )
        self.policy = policy
        self._pair_connector = pair_connector or LeastCostConnector()

    def attach(
        self,
        *,
        anchors: tuple[CandidateRoadAnchor, ...],
        connected_pairs: tuple[tuple[str, str], ...],
        fixed_graph: RoadGraph,
        suitability: WeightedSuitabilityResult,
        hard_mask: HardExclusionMask,
        pair_policy: LeastCostConnectorPolicy | None = None,
        extension_road_ids: frozenset[str] = frozenset(),
        forbidden: tuple[BaseGeometry, ...] = (),
    ) -> FixedNetworkAttachmentResult:
        ordered_anchors = _validate_anchors(anchors)
        if not isinstance(fixed_graph, RoadGraph):
            raise FixedNetworkAttachmentError("fixed_graph must be a RoadGraph")
        if fixed_graph.working_crs.srid != suitability.grid.working_srid:
            raise FixedNetworkAttachmentError(
                "fixed graph and suitability must use the same working_srid"
            )
        if hard_mask.grid != suitability.grid:
            raise FixedNetworkAttachmentError(
                "hard_mask must use exactly the suitability grid"
            )

        components = _components(ordered_anchors, connected_pairs)
        if len(components) > self.policy.max_attachments:
            raise FixedNetworkAttachmentError(
                "generated component count exceeds max_attachments"
            )
        fixed_targets = _fixed_targets(
            graph=fixed_graph,
            suitability=suitability,
            hard_mask=hard_mask,
        )
        index = SpatialSnapIndex(
            targets=tuple(
                SpatialSnapTarget(target_id=target.node_id, point=target.point)
                for target in fixed_targets
            ),
            working_srid=suitability.grid.working_srid,
            max_targets=self.policy.max_fixed_nodes,
        )
        fixed_by_id = {target.node_id: target for target in fixed_targets}
        anchor_by_id = {anchor.anchor_id: anchor for anchor in ordered_anchors}
        directions = (
            _dead_end_directions(fixed_graph, extension_road_ids)
            if self.policy.prefer_street_extensions else {}
        )
        obstacle_index = STRtree(forbidden) if directions else None
        source_index = (
            STRtree([edge.geometry for edge in fixed_graph.edges]) if directions else None
        )

        attachments = tuple(
            self._attach_component(
                component_index=index_value,
                component_anchor_ids=component,
                anchor_by_id=anchor_by_id,
                fixed_index=index,
                fixed_by_id=fixed_by_id,
                suitability=suitability,
                hard_mask=hard_mask,
                pair_policy=pair_policy,
                directions=directions, obstacle_index=obstacle_index, source_index=source_index,
            )
            for index_value, component in enumerate(components)
        )
        return FixedNetworkAttachmentResult(
            attachments=attachments,
            diagnostics=_diagnostics(
                attachments=attachments,
                valid_fixed_node_count=len(fixed_targets),
            ),
        )

    def _attach_component(
        self,
        *,
        component_index: int,
        component_anchor_ids: tuple[str, ...],
        anchor_by_id: dict[str, CandidateRoadAnchor],
        fixed_index: SpatialSnapIndex,
        fixed_by_id: dict[str, _FixedTarget],
        suitability: WeightedSuitabilityResult,
        hard_mask: HardExclusionMask,
        pair_policy: LeastCostConnectorPolicy | None,
        directions: dict[str, tuple[float, float]],
        obstacle_index: STRtree | None,
        source_index: STRtree | None,
    ) -> FixedNetworkAttachment:
        # A nearest node in Euclidean distance need not be reachable on the raster.
        # Keep only the closest bounded set across all anchors; one extra pair
        # lets us distinguish exhaustion from an incomplete search.
        candidates = nsmallest(
            _MAX_ROUTE_ATTEMPTS + 1,
            (
                (match.distance_m, anchor_id, match.target.target_id)
                for anchor_id in component_anchor_ids
                for match in fixed_index.candidates(
                    anchor_by_id[anchor_id].point,
                    tolerance_m=self.policy.max_distance_m,
                )[:_MAX_ROUTE_ATTEMPTS + 1]
            ),
        )

        if not candidates:
            return FixedNetworkAttachment(
                component_index=component_index,
                component_anchor_ids=component_anchor_ids,
                selected_anchor_id=component_anchor_ids[0],
                fixed_node_id=None,
                status=FixedNetworkAttachmentStatus.NO_FIXED_NODE_IN_RANGE,
                geometry=None,
                length_m=None,
                visited_cell_count=0,
            )

        # Prefer a short natural continuation, but never at the price of a large
        # detour. The usual nearest-node A* search is the fallback.
        if directions and np.array_equal(suitability.hard_excluded_mask, hard_mask.excluded):
            grid = suitability.grid
            limit = min(
                _EXTENSION_MAX_M, 4 * min(grid.cell_width_m, grid.cell_height_m),
                candidates[0][0] * _EXTENSION_DISTANCE_FACTOR,
            )
            weight = (pair_policy or LeastCostConnectorPolicy()).suitability_penalty_weight
            for distance, anchor_id, node_id in candidates[:_MAX_ROUTE_ATTEMPTS]:
                if distance > limit:
                    break
                direction = directions.get(node_id)
                if direction is None:
                    continue
                anchor = anchor_by_id[anchor_id]
                fixed = fixed_by_id[node_id]
                line = _extension_segment(
                    fixed.point, anchor.point, direction, suitability, weight, limit,
                    obstacle_index, source_index,
                )
                if line is not None:
                    return FixedNetworkAttachment(
                        component_index=component_index,
                        component_anchor_ids=component_anchor_ids,
                        selected_anchor_id=anchor_id,
                        fixed_node_id=node_id,
                        status=FixedNetworkAttachmentStatus.CONNECTED,
                        geometry=LineString(list(reversed(line.coords))),
                        length_m=float(line.length),
                        visited_cell_count=0,
                        is_street_extension=True,
                    )

        first_failure: FixedNetworkAttachment | None = None
        limited = len(candidates) > _MAX_ROUTE_ATTEMPTS
        visited = 0
        for _distance, anchor_id, node_id in candidates[:_MAX_ROUTE_ATTEMPTS]:
            attempt = self._route_pair(
                component_index=component_index,
                component_anchor_ids=component_anchor_ids,
                anchor=anchor_by_id[anchor_id],
                fixed=fixed_by_id[node_id],
                suitability=suitability,
                hard_mask=hard_mask,
                pair_policy=pair_policy,
            )
            visited += attempt.visited_cell_count
            if attempt.attached:
                return replace(attempt, visited_cell_count=visited)
            if first_failure is None:
                first_failure = attempt
            limited |= attempt.status is FixedNetworkAttachmentStatus.SEARCH_LIMIT_REACHED

        assert first_failure is not None
        return replace(
            first_failure,
            status=(
                FixedNetworkAttachmentStatus.SEARCH_LIMIT_REACHED
                if limited
                else FixedNetworkAttachmentStatus.NO_PATH
            ),
            visited_cell_count=visited,
        )

    def _route_pair(
        self,
        *,
        component_index: int,
        component_anchor_ids: tuple[str, ...],
        anchor: CandidateRoadAnchor,
        fixed: _FixedTarget,
        suitability: WeightedSuitabilityResult,
        hard_mask: HardExclusionMask,
        pair_policy: LeastCostConnectorPolicy | None,
    ) -> FixedNetworkAttachment:
        target_anchor = CandidateRoadAnchor(
            anchor_id=f"fixed-node:{fixed.node_id}",
            point=fixed.cell_center,
            zone_class=anchor.zone_class,
            zoning_cell_index=anchor.zoning_cell_index,
            raster_row=fixed.raster_row,
            raster_col=fixed.raster_col,
            suitability_score=float(
                suitability.scores[fixed.raster_row, fixed.raster_col]
            ),
        )

        if (
            anchor.raster_row == target_anchor.raster_row
            and anchor.raster_col == target_anchor.raster_col
        ):
            return _same_cell_attachment(
                component_index=component_index,
                component_anchor_ids=component_anchor_ids,
                anchor=anchor,
                fixed=fixed,
            )

        connection = self._pair_connector.connect(
            start=anchor,
            target=target_anchor,
            suitability=suitability,
            hard_mask=hard_mask,
            policy=pair_policy,
        )
        if connection.status is not LeastCostConnectionStatus.CONNECTED:
            status = (
                FixedNetworkAttachmentStatus.NO_PATH
                if connection.status is LeastCostConnectionStatus.NO_PATH
                else FixedNetworkAttachmentStatus.SEARCH_LIMIT_REACHED
            )
            return FixedNetworkAttachment(
                component_index=component_index,
                component_anchor_ids=component_anchor_ids,
                selected_anchor_id=anchor.anchor_id,
                fixed_node_id=fixed.node_id,
                status=status,
                geometry=None,
                length_m=None,
                visited_cell_count=connection.visited_cell_count,
            )

        assert connection.geometry is not None
        geometry = _extend_to_fixed_node(connection.geometry, fixed.point)
        return FixedNetworkAttachment(
            component_index=component_index,
            component_anchor_ids=component_anchor_ids,
            selected_anchor_id=anchor.anchor_id,
            fixed_node_id=fixed.node_id,
            status=FixedNetworkAttachmentStatus.CONNECTED,
            geometry=geometry,
            length_m=float(geometry.length),
            visited_cell_count=connection.visited_cell_count,
        )


def _dead_end_directions(
    graph: RoadGraph, eligible_ids: frozenset[str],
) -> dict[str, tuple[float, float]]:
    """Outward local tangent at degree-one nodes of eligible fixed streets."""
    incident: dict[str, list[RoadGraphEdge]] = {}
    for edge in graph.edges:
        for node_id in (edge.source.node_id, edge.target.node_id):
            incident.setdefault(node_id, []).append(edge)
    result: dict[str, tuple[float, float]] = {}
    for node_id, edges in incident.items():
        if len(edges) != 1:
            continue
        edge = edges[0]
        if not edge.is_fixed or edge.road_id not in eligible_ids:
            continue
        coords = list(edge.geometry.coords)
        if edge.source.node_id == node_id:
            coords.reverse()
        x, y = coords[-1]
        for px, py in reversed(coords[:-1]):
            length = hypot(x - px, y - py)
            if length > 1e-9:
                result[node_id] = ((x - px) / length, (y - py) / length)
                break
    return result


def _extension_segment(
    endpoint: NetworkPoint,
    target: NetworkPoint,
    direction: tuple[float, float],
    suitability: WeightedSuitabilityResult,
    weight: float,
    limit: float,
    obstacles: STRtree | None,
    source_index: STRtree | None,
    *,
    allow_target_contact: bool = False,
) -> LineString | None:
    start = (endpoint.x_m, endpoint.y_m)
    end = (target.x_m, target.y_m)
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = hypot(dx, dy)
    if length <= 1e-9 or length > limit:
        return None
    if (dx * direction[0] + dy * direction[1]) / length < _EXTENSION_MIN_COSINE:
        return None
    line = LineString((start, end))
    if not _within_valid_cells(line, suitability):
        return None
    if obstacles is not None and len(obstacles.query(line, predicate="intersects")):
        return None
    if _segment_cost(start, end, suitability, weight) > limit + 1e-9:
        return None
    # Only explicitly selected endpoints may touch other roads.
    if source_index is not None:
        contacts = MultiPoint((start, end)) if allow_target_contact else Point(start)
        for index in source_index.query(line, predicate="intersects"):
            if not contacts.covers(line.intersection(source_index.geometries[index])):
                return None
    return line


@dataclass(frozen=True, slots=True)
class ComponentLinkProposal:
    links: tuple[LineString, ...]
    eligible_nodes: tuple[int, ...]
    access_cuts: dict[str, tuple[Point, ...]]
    aligned_gap_indices: tuple[int, ...] = ()


def _aligned_gap_segment(
    a: _FixedTarget,
    b: _FixedTarget,
    directions: dict[str, tuple[float, float]],
    suitability: WeightedSuitabilityResult,
    weight: float,
    limit: float,
    obstacles: STRtree | None,
    graph_index: STRtree,
) -> LineString | None:
    da, db = directions.get(a.node_id), directions.get(b.node_id)
    if da is None or db is None:
        return None
    dx, dy = a.point.x_m - b.point.x_m, a.point.y_m - b.point.y_m
    distance = hypot(dx, dy)
    if distance <= 1e-9 or (dx * db[0] + dy * db[1]) / distance < _EXTENSION_MIN_COSINE:
        return None
    return _extension_segment(
        a.point, b.point, da, suitability, weight, limit, obstacles, graph_index,
        allow_target_contact=True,
    )


def propose_component_links(
    *,
    graph: RoadGraph,
    ground_road_ids: frozenset[str],
    suitability: WeightedSuitabilityResult,
    hard_mask: HardExclusionMask,
    policy: FixedNetworkAttachmentPolicy,
    pair_policy: LeastCostConnectorPolicy,
    forbidden: tuple[BaseGeometry, ...],
    extension_road_ids: frozenset[str] = frozenset(),
) -> tuple[tuple[LineString, ...], tuple[int, ...], dict[str, tuple[Point, ...]]]:
    """Compatibility entry point for callers that need only repair geometry."""
    proposal = propose_component_links_detailed(
        graph=graph, ground_road_ids=ground_road_ids, suitability=suitability,
        hard_mask=hard_mask, policy=policy, pair_policy=pair_policy, forbidden=forbidden,
        extension_road_ids=extension_road_ids,
    )
    return proposal.links, proposal.eligible_nodes, proposal.access_cuts


def propose_component_links_detailed(
    *,
    graph: RoadGraph,
    ground_road_ids: frozenset[str],
    suitability: WeightedSuitabilityResult,
    hard_mask: HardExclusionMask,
    policy: FixedNetworkAttachmentPolicy,
    pair_policy: LeastCostConnectorPolicy,
    forbidden: tuple[BaseGeometry, ...],
    extension_road_ids: frozenset[str] = frozenset(),
) -> ComponentLinkProposal:
    """Propose bounded A* links between actual post-noding graph components.

    Prefer exact nodes on ground-level roads in traversable raster cells.
    If a component has none, sample its ground edges for interior access.
    Return selected interior cut points by existing edge ID for exact noding.
    Rank components by size and link each to an earlier component
    when possible. Do not infer junctions from proximity or remove source roads.
    The caller must re-node, apply the vector guard and validate the result.
    """
    if graph.diagnostics.component_count <= 1:
        return ComponentLinkProposal((), (), {})
    if (
        graph.diagnostics.component_count > policy.max_attachments + 1
        or len(graph.nodes) > policy.max_fixed_nodes
    ):
        return ComponentLinkProposal((), (), {})

    parent = {node.node.node_id: node.node.node_id for node in graph.nodes}
    for edge in graph.edges:
        _union(parent, edge.source.node_id, edge.target.node_id)
    by_root: dict[str, list[str]] = {}
    for node_id in parent:
        by_root.setdefault(_find(parent, node_id), []).append(node_id)
    groups = sorted(
        (tuple(sorted(group)) for group in by_root.values()),
        key=lambda group: (-len(group), group),
    )
    ranks = {node_id: index for index, group in enumerate(groups) for node_id in group}
    ground_nodes = {
        node_id
        for edge in graph.edges if edge.road_id in ground_road_ids
        for node_id in (edge.source.node_id, edge.target.node_id)
    }
    valid = suitability.valid_mask & ~hard_mask.excluded
    # With corner-cut prevention, diagonal moves cannot join different
    # four-connected islands. Use eight-connectivity only when permitted.
    structure = (
        np.ones((3, 3), dtype=np.bool_)
        if pair_policy.allow_diagonal and not pair_policy.prevent_corner_cutting
        else None
    )
    islands, _ = label(valid, structure=structure)
    targets: dict[str, _FixedTarget] = {}
    for node in graph.nodes:
        node_id = node.node.node_id
        if node_id not in ground_nodes:
            continue
        cell = _cell_for_point(node.point, suitability)
        if cell is None or not valid[cell]:
            continue
        row, col = cell
        targets[node_id] = _FixedTarget(
            node_id, node.point, row, col, _cell_center(suitability, row=row, col=col),
        )

    # A road can pass through a traversable cell even when both graph
    # endpoints are outside it. Sample only components without node access.
    access_ids: list[list[str]] = [
        [node_id for node_id in group if node_id in targets] for group in groups
    ]
    missing = {rank for rank, ids in enumerate(access_ids) if not ids}
    access_edges: dict[str, str] = {}
    sampled_cells: set[tuple[int, int, int]] = set()
    spacing = min(suitability.grid.cell_width_m, suitability.grid.cell_height_m) / 2
    sample_budget = 100_000
    for edge in graph.edges:
        rank = ranks[edge.source.node_id]
        if rank not in missing or edge.road_id not in ground_road_ids:
            continue
        # Bound sampling work even for very long source roads.
        count = max(1, ceil(edge.length_m / spacing))
        if count > sample_budget:
            continue
        sample_budget -= count
        for step in range(1, count):
            point = edge.geometry.interpolate(step / count, normalized=True)
            position = NetworkPoint(x_m=float(point.x), y_m=float(point.y))
            cell = _cell_for_point(position, suitability)
            if cell is None or not valid[cell] or (rank, *cell) in sampled_cells:
                continue
            if len(targets) >= policy.max_fixed_nodes:
                break
            row, col = cell
            target_id = f"access:{edge.edge_id}:{step}"
            targets[target_id] = _FixedTarget(
                target_id, position, row, col,
                _cell_center(suitability, row=row, col=col),
            )
            ranks[target_id] = rank
            access_ids[rank].append(target_id)
            access_edges[target_id] = edge.edge_id
            sampled_cells.add((rank, row, col))

    eligible = tuple(len(ids) for ids in access_ids)
    selected_cuts: dict[str, list[Point]] = {}

    def result() -> ComponentLinkProposal:
        return ComponentLinkProposal(
            tuple(links), eligible,
            {edge_id: tuple(points) for edge_id, points in selected_cuts.items()},
            tuple(aligned_gap_indices),
        )

    index = SpatialSnapIndex(
        targets=tuple(
            SpatialSnapTarget(target.node_id, target.point) for target in targets.values()
        ),
        working_srid=graph.working_crs.srid,
        max_targets=policy.max_fixed_nodes,
    )
    obstacle_index = STRtree(forbidden) if forbidden else None
    connector = LeastCostConnector()
    links: list[LineString] = []
    aligned_gap_indices: list[int] = []
    directions = (
        _dead_end_directions(graph, extension_road_ids & ground_road_ids)
        if policy.prefer_aligned_component_gaps
        and np.array_equal(suitability.hard_excluded_mask, hard_mask.excluded)
        else {}
    )
    graph_index = STRtree([edge.geometry for edge in graph.edges]) if directions else None
    comparisons = 0
    for rank, group in enumerate(access_ids[1:], start=1):
        pairs: list[tuple[float, str, str]] = []
        for node_id in group:
            start = targets.get(node_id)
            if start is None:
                continue
            cell = (start.raster_row, start.raster_col)
            matches = index.candidates(start.point, tolerance_m=policy.max_distance_m)
            comparisons += len(matches)
            if comparisons > 1_000_000:
                return result()
            for match in matches:
                other_id = match.target.target_id
                if ranks[other_id] >= rank:
                    continue
                target = targets[other_id]
                if islands[cell] != islands[target.raster_row, target.raster_col]:
                    continue
                pairs.append((match.distance_m, node_id, other_id))

        ordered_pairs = sorted(pairs)
        # Do not complete arbitrary dead ends within an already connected graph.
        preferred = False
        if directions and graph_index is not None and ordered_pairs:
            limit = min(
                _EXTENSION_MAX_M,
                4 * min(suitability.grid.cell_width_m, suitability.grid.cell_height_m),
                ordered_pairs[0][0] * _EXTENSION_DISTANCE_FACTOR,
            )
            for distance, first, second in ordered_pairs[:_MAX_ROUTE_ATTEMPTS]:
                if distance > limit:
                    break
                gap = _aligned_gap_segment(
                    targets[first], targets[second], directions, suitability,
                    pair_policy.suitability_penalty_weight, limit, obstacle_index, graph_index,
                )
                if gap is None or any(gap.intersects(previous) for previous in links):
                    continue
                aligned_gap_indices.append(len(links))
                links.append(gap)
                preferred = True
                break
        if preferred:
            continue

        tried_cells: set[tuple[int, int, int, int]] = set()
        for _, first, second in ordered_pairs:
            a, b = targets[first], targets[second]
            cell_pair = (a.raster_row, a.raster_col, b.raster_row, b.raster_col)
            if cell_pair in tried_cells:
                continue
            if len(tried_cells) >= _MAX_ROUTE_ATTEMPTS:
                break
            tried_cells.add(cell_pair)
            line = _route_graph_nodes(
                a, b, connector=connector, suitability=suitability,
                hard_mask=hard_mask, policy=pair_policy,
            )
            if line is None or (
                obstacle_index is not None and
                len(obstacle_index.query(line, predicate="intersects"))
            ):
                continue
            links.append(line)
            for target in (a, b):
                edge_id = access_edges.get(target.node_id)
                if edge_id is not None:
                    selected_cuts.setdefault(edge_id, []).append(
                        Point(target.point.x_m, target.point.y_m)
                    )
            break
    return result()


def _route_graph_nodes(
    a: _FixedTarget,
    b: _FixedTarget,
    *,
    connector: LeastCostConnector,
    suitability: WeightedSuitabilityResult,
    hard_mask: HardExclusionMask,
    policy: LeastCostConnectorPolicy,
) -> LineString | None:
    start = (a.point.x_m, a.point.y_m)
    end = (b.point.x_m, b.point.y_m)
    if (a.raster_row, a.raster_col) == (b.raster_row, b.raster_col):
        return LineString((start, end)) if start != end else None

    def anchor(target: _FixedTarget) -> CandidateRoadAnchor:
        return CandidateRoadAnchor(
            anchor_id=target.node_id,
            point=target.cell_center,
            zone_class=ZoneClass.RESIDENTIAL,
            zoning_cell_index=0,
            raster_row=target.raster_row,
            raster_col=target.raster_col,
            suitability_score=float(suitability.scores[target.raster_row, target.raster_col]),
        )

    result = connector.connect(
        start=anchor(a), target=anchor(b), suitability=suitability,
        hard_mask=hard_mask, policy=policy,
    )
    if result.geometry is None:
        return None
    coords = list(result.geometry.coords)
    if start != coords[0]:
        coords.insert(0, start)
    if end != coords[-1]:
        coords.append(end)
    line = LineString(coords)
    return line if line.is_valid and line.length > 0 else None


def _validate_anchors(
    anchors: tuple[CandidateRoadAnchor, ...],
) -> tuple[CandidateRoadAnchor, ...]:
    if not isinstance(anchors, tuple):
        raise FixedNetworkAttachmentError("anchors must be an immutable tuple")
    if any(not isinstance(anchor, CandidateRoadAnchor) for anchor in anchors):
        raise FixedNetworkAttachmentError(
            "anchors must contain only CandidateRoadAnchor values"
        )
    ordered = tuple(sorted(anchors, key=lambda item: item.anchor_id))
    ids = tuple(anchor.anchor_id for anchor in ordered)
    if len(ids) != len(set(ids)):
        raise FixedNetworkAttachmentError("anchor ids must be unique")
    return ordered


def _components(
    anchors: tuple[CandidateRoadAnchor, ...],
    connected_pairs: tuple[tuple[str, str], ...],
) -> tuple[tuple[str, ...], ...]:
    if not isinstance(connected_pairs, tuple):
        raise FixedNetworkAttachmentError(
            "connected_pairs must be an immutable tuple"
        )
    ids = tuple(anchor.anchor_id for anchor in anchors)
    known = set(ids)
    parent = {anchor_id: anchor_id for anchor_id in ids}
    for pair in connected_pairs:
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise FixedNetworkAttachmentError(
                "connected_pairs entries must be two-item tuples"
            )
        first, second = pair
        if first not in known or second not in known:
            raise FixedNetworkAttachmentError(
                "connected pair references unknown anchor"
            )
        if first == second:
            raise FixedNetworkAttachmentError(
                "connected pair endpoints must differ"
            )
        _union(parent, first, second)

    groups: dict[str, list[str]] = {}
    for anchor_id in ids:
        groups.setdefault(_find(parent, anchor_id), []).append(anchor_id)
    return tuple(
        sorted(
            (tuple(sorted(group)) for group in groups.values()),
            key=lambda group: group[0],
        )
    )


def _fixed_targets(
    *,
    graph: RoadGraph,
    suitability: WeightedSuitabilityResult,
    hard_mask: HardExclusionMask,
) -> tuple[_FixedTarget, ...]:
    targets: list[_FixedTarget] = []
    for node in sorted(graph.nodes, key=lambda item: item.node.node_id):
        if not node.is_fixed:
            continue
        cell = _cell_for_point(node.point, suitability)
        if cell is None:
            continue
        row, col = cell
        if not bool(suitability.valid_mask[row, col]) or bool(hard_mask.excluded[row, col]):
            continue
        targets.append(
            _FixedTarget(
                node_id=node.node.node_id,
                point=node.point,
                raster_row=row,
                raster_col=col,
                cell_center=_cell_center(suitability, row=row, col=col),
            )
        )
    return tuple(targets)


def _cell_for_point(
    point: NetworkPoint,
    suitability: WeightedSuitabilityResult,
) -> tuple[int, int] | None:
    grid = suitability.grid
    min_x, min_y, max_x, max_y = grid.bounds
    if (
        point.x_m < min_x
        or point.x_m > max_x
        or point.y_m < min_y
        or point.y_m > max_y
    ):
        return None
    col = floor((point.x_m - min_x) / grid.cell_width_m)
    row = floor((max_y - point.y_m) / grid.cell_height_m)
    col = min(grid.width - 1, max(0, col))
    row = min(grid.height - 1, max(0, row))
    return row, col


def _cell_center(
    suitability: WeightedSuitabilityResult,
    *,
    row: int,
    col: int,
) -> NetworkPoint:
    grid = suitability.grid
    min_x, _min_y, _max_x, max_y = grid.bounds
    return NetworkPoint(
        x_m=min_x + (col + 0.5) * grid.cell_width_m,
        y_m=max_y - (row + 0.5) * grid.cell_height_m,
    )


def _same_cell_attachment(
    *,
    component_index: int,
    component_anchor_ids: tuple[str, ...],
    anchor: CandidateRoadAnchor,
    fixed: _FixedTarget,
) -> FixedNetworkAttachment:
    distance = hypot(
        anchor.point.x_m - fixed.point.x_m,
        anchor.point.y_m - fixed.point.y_m,
    )
    if distance <= 1e-9:
        return FixedNetworkAttachment(
            component_index=component_index,
            component_anchor_ids=component_anchor_ids,
            selected_anchor_id=anchor.anchor_id,
            fixed_node_id=fixed.node_id,
            status=FixedNetworkAttachmentStatus.ALREADY_CONNECTED,
            geometry=None,
            length_m=0.0,
            visited_cell_count=0,
        )
    geometry = LineString(
        (
            (anchor.point.x_m, anchor.point.y_m),
            (fixed.point.x_m, fixed.point.y_m),
        )
    )
    return FixedNetworkAttachment(
        component_index=component_index,
        component_anchor_ids=component_anchor_ids,
        selected_anchor_id=anchor.anchor_id,
        fixed_node_id=fixed.node_id,
        status=FixedNetworkAttachmentStatus.CONNECTED,
        geometry=geometry,
        length_m=float(geometry.length),
        visited_cell_count=0,
    )


def _extend_to_fixed_node(
    geometry: LineString,
    fixed_point: NetworkPoint,
) -> LineString:
    coordinates = list(geometry.coords)
    last_x, last_y = coordinates[-1][:2]
    if hypot(last_x - fixed_point.x_m, last_y - fixed_point.y_m) <= 1e-9:
        return geometry
    coordinates.append((fixed_point.x_m, fixed_point.y_m))
    result = LineString(coordinates)
    if result.is_empty or not result.is_valid or result.length <= 0.0:
        raise FixedNetworkAttachmentError(
            "attachment extension to fixed node produced invalid geometry"
        )
    return result


def _diagnostics(
    *,
    attachments: tuple[FixedNetworkAttachment, ...],
    valid_fixed_node_count: int,
) -> FixedNetworkAttachmentDiagnostics:
    return FixedNetworkAttachmentDiagnostics(
        component_count=len(attachments),
        attached_component_count=sum(item.attached for item in attachments),
        already_connected_count=sum(
            item.status is FixedNetworkAttachmentStatus.ALREADY_CONNECTED
            for item in attachments
        ),
        no_fixed_node_count=sum(
            item.status is FixedNetworkAttachmentStatus.NO_FIXED_NODE_IN_RANGE
            for item in attachments
        ),
        no_path_count=sum(
            item.status is FixedNetworkAttachmentStatus.NO_PATH
            for item in attachments
        ),
        search_limit_reached_count=sum(
            item.status is FixedNetworkAttachmentStatus.SEARCH_LIMIT_REACHED
            for item in attachments
        ),
        valid_fixed_node_count=valid_fixed_node_count,
        routed_attachment_count=sum(
            item.geometry is not None and item.attached for item in attachments
        ),
        visited_cell_count=sum(item.visited_cell_count for item in attachments),
        street_extension_count=sum(item.is_street_extension for item in attachments),
    )


def _find(parent: dict[str, str], value: str) -> str:
    root = value
    while parent[root] != root:
        root = parent[root]
    while parent[value] != value:
        next_value = parent[value]
        parent[value] = root
        value = next_value
    return root


def _union(parent: dict[str, str], first: str, second: str) -> None:
    first_root = _find(parent, first)
    second_root = _find(parent, second)
    if first_root == second_root:
        return
    lower, higher = sorted((first_root, second_root))
    parent[higher] = lower
