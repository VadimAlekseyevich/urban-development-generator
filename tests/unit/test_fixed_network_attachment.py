import numpy as np
from shapely.geometry import LineString, box

from core.urban_generator.domain import NetworkPoint, WorldStateContract
from core.urban_generator.roads import (
    CandidateRoadAnchor,
    LeastCostConnectorPolicy,
    NodedRoad,
    RoadGraphBuilder,
    RoadGraphInput,
    SemanticRoad,
)
from core.urban_generator.roads.endpoint_snapping import EndpointRoadSnappingPolicy
from core.urban_generator.roads.fixed_network_attachment import (
    FixedNetworkAttachmentConnector,
    FixedNetworkAttachmentPolicy,
    FixedNetworkAttachmentStatus,
    propose_component_links,
    propose_component_links_detailed,
)
from core.urban_generator.roads.road_graph_cleanup import RoadGraphCleanupPolicy
from core.urban_generator.stages.roads import RoadStage, _retained_semantic_roads
from core.urban_generator.suitability import (
    HardExclusionMask,
    SuitabilityGridSpec,
    WeightedSuitabilityResult,
)
from core.urban_generator.zoning import ZoneClass

WORKING_SRID = 32637


def _surface() -> tuple[WeightedSuitabilityResult, HardExclusionMask]:
    grid = SuitabilityGridSpec(
        working_srid=WORKING_SRID,
        bounds=(0.0, 0.0, 4.0, 4.0),
        width=4,
        height=4,
    )
    hard = HardExclusionMask(
        grid=grid,
        excluded=np.zeros(grid.shape, dtype=np.bool_),
        source_codes=("boundary",),
    )
    suitability = WeightedSuitabilityResult(
        grid=grid,
        scores=np.ones(grid.shape, dtype=np.float64),
        valid_mask=np.ones(grid.shape, dtype=np.bool_),
        hard_excluded_mask=hard.excluded,
        config_version="1",
        config_fingerprint="a" * 64,
        factor_versions=(("constant", "1"),),
    )
    return suitability, hard


def _anchor(
    anchor_id: str,
    x: float,
    y: float,
    row: int,
    col: int,
) -> CandidateRoadAnchor:
    return CandidateRoadAnchor(
        anchor_id=anchor_id,
        point=NetworkPoint(x_m=x, y_m=y),
        zone_class=ZoneClass.RESIDENTIAL,
        zoning_cell_index=0,
        raster_row=row,
        raster_col=col,
        suitability_score=1.0,
    )


def _fixed_graph():
    return RoadGraphBuilder(working_srid=WORKING_SRID).build(
        (
            RoadGraphInput(
                road=NodedRoad(
                    road_id="fixed",
                    parts=(LineString(((0.0, 0.0), (4.0, 0.0))),),
                ),
                state=WorldStateContract.fixed_source(),
            ),
        )
    )


def test_generated_component_attaches_to_exact_fixed_graph_node() -> None:
    suitability, hard = _surface()
    anchor = _anchor("a", 0.5, 0.5, 3, 0)

    result = FixedNetworkAttachmentConnector(
        policy=FixedNetworkAttachmentPolicy(max_distance_m=2.0),
    ).attach(
        anchors=(anchor,),
        connected_pairs=(),
        fixed_graph=_fixed_graph(),
        suitability=suitability,
        hard_mask=hard,
    )

    assert result.complete is True
    attachment = result.attachments[0]
    assert attachment.status is FixedNetworkAttachmentStatus.CONNECTED
    assert attachment.fixed_node_id is not None
    assert attachment.geometry is not None
    assert tuple(attachment.geometry.coords)[-1] == (0.0, 0.0)
    assert result.diagnostics.attached_component_count == 1


def test_one_attachment_is_created_per_generated_connected_component() -> None:
    suitability, hard = _surface()
    anchors = (
        _anchor("a", 0.5, 0.5, 3, 0),
        _anchor("b", 1.5, 0.5, 3, 1),
        _anchor("c", 3.5, 0.5, 3, 3),
    )
    result = FixedNetworkAttachmentConnector(
        policy=FixedNetworkAttachmentPolicy(max_distance_m=5.0),
    ).attach(
        anchors=anchors,
        connected_pairs=(("a", "b"),),
        fixed_graph=_fixed_graph(),
        suitability=suitability,
        hard_mask=hard,
    )

    assert result.diagnostics.component_count == 2
    assert result.diagnostics.attached_component_count == 2
    assert result.complete is True


def test_component_without_fixed_node_in_range_is_explicitly_unattached() -> None:
    suitability, hard = _surface()
    anchor = _anchor("far", 3.5, 3.5, 0, 3)

    result = FixedNetworkAttachmentConnector(
        policy=FixedNetworkAttachmentPolicy(max_distance_m=1.0),
    ).attach(
        anchors=(anchor,),
        connected_pairs=(),
        fixed_graph=_fixed_graph(),
        suitability=suitability,
        hard_mask=hard,
    )

    assert result.complete is False
    assert (
        result.attachments[0].status
        is FixedNetworkAttachmentStatus.NO_FIXED_NODE_IN_RANGE
    )


def test_attachment_tries_reachable_alternative_when_nearest_node_is_blocked() -> None:
    suitability, _ = _surface()
    excluded = np.zeros(suitability.grid.shape, dtype=np.bool_)
    excluded[:, 1] = True
    hard = HardExclusionMask(
        grid=suitability.grid, excluded=excluded, source_codes=("wall",),
    )
    suitability = WeightedSuitabilityResult(
        grid=suitability.grid,
        scores=np.where(excluded, 0.0, 1.0),
        valid_mask=~excluded,
        hard_excluded_mask=hard.excluded,
        config_version="1",
        config_fingerprint="a" * 64,
        factor_versions=(("constant", "1"),),
    )
    graph = RoadGraphBuilder(working_srid=WORKING_SRID).build((
        RoadGraphInput(
            NodedRoad("near", (LineString(((2.5, 0.5), (3.5, 0.5))),)),
            WorldStateContract.fixed_source(),
        ),
        RoadGraphInput(
            NodedRoad("reachable", (LineString(((0.5, 3.5), (0.5, 3.9))),)),
            WorldStateContract.fixed_source(),
        ),
    ))
    connector = FixedNetworkAttachmentConnector(
        policy=FixedNetworkAttachmentPolicy(max_distance_m=4.0),
    )
    kwargs = dict(
        anchors=(_anchor("a", 0.5, 0.5, 3, 0),),
        connected_pairs=(),
        fixed_graph=graph,
        suitability=suitability,
        hard_mask=hard,
    )
    result = connector.attach(**kwargs)
    assert result.complete
    attachment = result.attachments[0]
    assert attachment.geometry is not None
    assert tuple(attachment.geometry.coords)[-1] == (0.5, 3.5)
    assert all(x == 0.5 for x, _ in attachment.geometry.coords)
    assert attachment.visited_cell_count > 4
    assert connector.attach(**kwargs) == result


def test_final_component_links_join_isolated_source_roads_without_moving_endpoints() -> None:
    suitability, hard = _surface()
    graph = RoadGraphBuilder(working_srid=WORKING_SRID).build((
        RoadGraphInput(
            NodedRoad("a", (LineString(((0.2, 0.5), (0.8, 0.5))),)),
            WorldStateContract.fixed_source(),
        ),
        RoadGraphInput(
            NodedRoad("b", (LineString(((3.2, 0.5), (3.8, 0.5))),)),
            WorldStateContract.fixed_source(),
        ),
    ))
    kwargs = dict(
        graph=graph, ground_road_ids=frozenset({"a", "b"}),
        suitability=suitability, hard_mask=hard,
        policy=FixedNetworkAttachmentPolicy(max_distance_m=4.0),
        pair_policy=LeastCostConnectorPolicy(),
        forbidden=(),
    )
    links, eligible, cuts = propose_component_links(**kwargs)
    assert cuts == {}
    assert eligible == (2, 2)
    assert len(links) == 1
    assert set((links[0].coords[0], links[0].coords[-1])) == {(0.8, 0.5), (3.2, 0.5)}
    result = RoadGraphBuilder(working_srid=WORKING_SRID).build(tuple(
        RoadGraphInput(NodedRoad(edge.road_id, (edge.geometry,)), edge.state)
        for edge in graph.edges
    ) + (
        RoadGraphInput(NodedRoad("link", links), WorldStateContract.fixed_source()),
    ))
    assert result.diagnostics.component_count == 1
    assert propose_component_links(**kwargs) == (links, eligible, {})

    kwargs["ground_road_ids"] = frozenset({"a"})
    assert propose_component_links(**kwargs) == ((), (2, 0), {})


def test_final_component_links_respect_raster_wall_and_vector_guard() -> None:
    suitability, _ = _surface()
    excluded = np.zeros(suitability.grid.shape, dtype=np.bool_)
    excluded[:, 1] = True
    hard = HardExclusionMask(
        grid=suitability.grid, excluded=excluded, source_codes=("wall",),
    )
    suitability = WeightedSuitabilityResult(
        grid=suitability.grid, scores=np.where(excluded, 0.0, 1.0),
        valid_mask=~excluded, hard_excluded_mask=hard.excluded,
        config_version="1", config_fingerprint="a" * 64,
        factor_versions=(("constant", "1"),),
    )
    graph = RoadGraphBuilder(working_srid=WORKING_SRID).build((
        RoadGraphInput(
            NodedRoad("a", (LineString(((0.2, 0.5), (0.8, 0.5))),)),
            WorldStateContract.fixed_source(),
        ),
        RoadGraphInput(
            NodedRoad("b", (LineString(((3.2, 0.5), (3.8, 0.5))),)),
            WorldStateContract.fixed_source(),
        ),
    ))
    common = dict(
        graph=graph, ground_road_ids=frozenset({"a", "b"}),
        policy=FixedNetworkAttachmentPolicy(max_distance_m=4.0),
        pair_policy=LeastCostConnectorPolicy(),
    )
    links, eligible, cuts = propose_component_links(
        **common, suitability=suitability, hard_mask=hard, forbidden=(),
    )
    assert links == ()
    assert eligible == (2, 2)
    assert cuts == {}
    suitability, hard = _surface()
    links, _, _ = propose_component_links(
        **common, suitability=suitability, hard_mask=hard,
        forbidden=(box(1.0, 0.0, 2.0, 4.0),),
    )
    assert links == ()


def test_component_without_eligible_endpoints_can_attach_inside_ground_edge() -> None:
    suitability, hard = _surface()
    source = WorldStateContract.fixed_source()
    roads = (
        SemanticRoad("main", LineString(((0.2, 0.5), (0.8, 0.5)))),
        SemanticRoad("isolated", LineString(((2.5, -1.0), (2.5, 5.0)))),
    )
    inputs = []
    for road in roads:
        assert isinstance(road.geometry, LineString)
        inputs.append(RoadGraphInput(NodedRoad(road.road_id, (road.geometry,)), source))
    graph = RoadGraphBuilder(working_srid=WORKING_SRID).build(tuple(inputs))
    links, eligible, cuts = propose_component_links(
        graph=graph, ground_road_ids=frozenset({"main", "isolated"}),
        suitability=suitability, hard_mask=hard,
        policy=FixedNetworkAttachmentPolicy(max_distance_m=4.0),
        pair_policy=LeastCostConnectorPolicy(), forbidden=(),
    )
    assert len(links) == 1
    assert all(eligible)
    assert len(cuts) == 1
    retained = _retained_semantic_roads(graph, roads, cuts)
    repair = SemanticRoad("repair", links[0])
    rebuilt = RoadStage._build_graph(
        roads=retained + (repair,),
        states={road.road_id: source for road in (*roads, repair)},
        working_srid=WORKING_SRID,
        endpoint_policy=EndpointRoadSnappingPolicy(tolerance_m=0),
        cleanup_policy=RoadGraphCleanupPolicy(),
    )
    assert rebuilt is not None
    assert rebuilt.diagnostics.component_count == 1
    assert abs(sum(edge.length_m for edge in rebuilt.edges if edge.road_id == "isolated")
               - roads[1].geometry.length) < 1e-9


def _extension_graph():
    source = WorldStateContract.fixed_source()
    return RoadGraphBuilder(working_srid=WORKING_SRID).build((
        RoadGraphInput(
            NodedRoad("main", (LineString(((0.5, 1.5), (1.5, 1.5))),)), source,
        ),
        RoadGraphInput(
            NodedRoad("near", (LineString(((2.5, 0.2), (2.5, 0.6))),)), source,
        ),
    ))


def test_attachment_prefers_short_aligned_existing_street_continuation() -> None:
    suitability, hard = _surface()
    connector = FixedNetworkAttachmentConnector(
        policy=FixedNetworkAttachmentPolicy(max_distance_m=4, prefer_street_extensions=True),
    )
    result = connector.attach(
        anchors=(_anchor("a", 2.5, 1.5, 2, 2),), connected_pairs=(),
        fixed_graph=_extension_graph(), suitability=suitability, hard_mask=hard,
        extension_road_ids=frozenset({"main"}),
    )
    attachment = result.attachments[0]
    assert attachment.is_street_extension
    assert attachment.geometry is not None
    assert tuple(attachment.geometry.coords) == ((2.5, 1.5), (1.5, 1.5))
    assert result.diagnostics.street_extension_count == 1
    assert result.complete


def test_attachment_falls_back_when_extension_is_blocked_or_ineligible() -> None:
    suitability, hard = _surface()
    connector = FixedNetworkAttachmentConnector(
        policy=FixedNetworkAttachmentPolicy(max_distance_m=4, prefer_street_extensions=True),
    )
    for ids, obstacles in (
        (frozenset({"main"}), (box(1.9, 1.4, 2.1, 1.6),)),
        (frozenset(), ()),
    ):
        result = connector.attach(
            anchors=(_anchor("a", 2.5, 1.5, 2, 2),), connected_pairs=(),
            fixed_graph=_extension_graph(), suitability=suitability, hard_mask=hard,
            extension_road_ids=ids, forbidden=obstacles,
        )
        attachment = result.attachments[0]
        assert not attachment.is_street_extension
        assert result.complete
        assert attachment.geometry is not None
        assert attachment.geometry.coords[-1] == (2.5, 0.6)


def test_attachment_does_not_prefer_a_backward_or_sharp_turn() -> None:
    suitability, hard = _surface()
    result = FixedNetworkAttachmentConnector(
        policy=FixedNetworkAttachmentPolicy(max_distance_m=4, prefer_street_extensions=True),
    ).attach(
        anchors=(_anchor("a", 1.5, 2.5, 1, 1),), connected_pairs=(),
        fixed_graph=_extension_graph(), suitability=suitability, hard_mask=hard,
        extension_road_ids=frozenset({"main"}),
    )
    assert result.complete
    assert not result.attachments[0].is_street_extension


def _gap_graph(*, offset: float = 0.0):
    return RoadGraphBuilder(working_srid=WORKING_SRID).build((
        RoadGraphInput(
            NodedRoad("left", (LineString(((0.2, 1.5), (0.8, 1.5))),)),
            WorldStateContract.fixed_source(),
        ),
        RoadGraphInput(
            NodedRoad("right", (LineString(((3.2, 1.5 + offset), (3.8, 1.5 + offset))),)),
            WorldStateContract.fixed_source(),
        ),
    ))


def test_component_repair_prefers_direct_gap_between_facing_fixed_dead_ends() -> None:
    suitability, hard = _surface()
    graph = _gap_graph()
    kwargs = dict(
        graph=graph, ground_road_ids=frozenset({"left", "right"}),
        extension_road_ids=frozenset({"left", "right"}),
        suitability=suitability, hard_mask=hard,
        policy=FixedNetworkAttachmentPolicy(
            max_distance_m=4, prefer_aligned_component_gaps=True,
        ),
        pair_policy=LeastCostConnectorPolicy(), forbidden=(),
    )
    proposal = propose_component_links_detailed(**kwargs)
    assert proposal.aligned_gap_indices == (0,)
    assert len(proposal.links) == 1
    assert set(proposal.links[0].coords) == {(0.8, 1.5), (3.2, 1.5)}
    assert abs(proposal.links[0].length - 2.4) < 1e-9
    assert proposal == propose_component_links_detailed(**kwargs)
    assert propose_component_links(**kwargs) == (
        proposal.links, proposal.eligible_nodes, proposal.access_cuts,
    )
    rebuilt = RoadGraphBuilder(working_srid=WORKING_SRID).build(tuple(
        RoadGraphInput(NodedRoad(edge.road_id, (edge.geometry,)), edge.state)
        for edge in graph.edges
    ) + (
        RoadGraphInput(NodedRoad("gap", proposal.links), WorldStateContract.fixed_source()),
    ))
    assert rebuilt.diagnostics.component_count == 1
    connected = propose_component_links_detailed(**{**kwargs, "graph": rebuilt})
    assert not connected.links and not connected.aligned_gap_indices


def test_component_gap_preference_rejects_obstacle_angle_or_ineligible_street() -> None:
    suitability, hard = _surface()
    common = dict(
        ground_road_ids=frozenset({"left", "right"}),
        suitability=suitability, hard_mask=hard,
        policy=FixedNetworkAttachmentPolicy(
            max_distance_m=4, prefer_aligned_component_gaps=True,
        ),
        pair_policy=LeastCostConnectorPolicy(),
    )
    for graph, ids, forbidden in (
        (_gap_graph(), frozenset({"left", "right"}), (box(1.2, 1.4, 2.8, 1.6),)),
        (_gap_graph(offset=1.9), frozenset({"left", "right"}), ()),
        (_gap_graph(), frozenset({"left"}), ()),
    ):
        result = propose_component_links_detailed(
            **common, graph=graph, extension_road_ids=ids, forbidden=forbidden,
        )
        assert not result.aligned_gap_indices
        assert all(not line.intersects(item) for line in result.links for item in forbidden)
