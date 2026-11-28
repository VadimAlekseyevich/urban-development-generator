import uuid
from dataclasses import replace

import numpy as np
from shapely.geometry import LineString, Point, box

from core.urban_generator.constraints import ConstraintRegistry, RegisteredConstraintEngine
from core.urban_generator.domain import (
    ConfigRef,
    CorrelationMetadata,
    NetworkPoint,
    ProjectRef,
    ProjectSettings,
    RunContext,
    RunMode,
    SnapshotLayerKind,
    SnapshotLayerRef,
    TerritorySnapshot,
    WorldStateContract,
)
from core.urban_generator.roads import (
    CandidateRoadAnchorPolicy,
    LeastCostConnectorPolicy,
    MSTBaselineConnector,
    RoadValidationPolicy,
    SemanticRoad,
)
from core.urban_generator.roads.candidate_anchors import CandidateRoadAnchor
from core.urban_generator.roads.endpoint_snapping import EndpointRoadSnappingPolicy
from core.urban_generator.roads.fixed_network_attachment import (
    FixedNetworkAttachmentPolicy,
)
from core.urban_generator.roads.geometry_refinement import (
    refine_road_geometry,
    straighten_generated_routes,
)
from core.urban_generator.roads.road_graph import RoadGraph, RoadGraphBuilder, RoadGraphInput
from core.urban_generator.roads.rule_based_growth import _physical_anchor_distances
from core.urban_generator.roads.semantic_noding import NodedRoad
from core.urban_generator.roads.street_reuse import (
    reuse_existing_streets,
    screen_source_served_anchors,
)
from core.urban_generator.stages import (
    ConstraintMaskStage,
    ConstraintMaskStageConfig,
    ConstraintMaskStageInput,
    SuitabilityStage,
    SuitabilityStageConfig,
    SuitabilityStageInput,
    ZoningStage,
    ZoningStageConfig,
    ZoningStageInput,
)
from core.urban_generator.stages.roads import (
    FixedRoadStageInput,
    RoadStage,
    RoadStageConfig,
    RoadStageInput,
    _remove_forbidden_generated_edges,
    _routing_inputs,
)
from core.urban_generator.suitability import (
    HardExclusionBoundary,
    SuitabilityConfig,
    SuitabilityFactorConfig,
    SuitabilityFactorResult,
    SuitabilityGridSpec,
    SuitabilityNormalization,
    SuitabilityThresholds,
)
from core.urban_generator.zoning import ZoneClass, ZoneClassConfig, ZoningConfig

WORKING_SRID = 32637


class ConstantFactor:
    code = "constant"
    version = "1"

    def evaluate(
        self,
        *,
        grid: SuitabilityGridSpec,
        snapshot: TerritorySnapshot,
        context: RunContext,
    ) -> SuitabilityFactorResult:
        return SuitabilityFactorResult(
            code=self.code,
            version=self.version,
            grid=grid,
            values=np.ones(grid.shape, dtype=np.float64),
            valid_mask=np.ones(grid.shape, dtype=np.bool_),
        )


def _snapshot(mode: RunMode) -> TerritorySnapshot:
    roads = (
        (
            SnapshotLayerRef(
                kind=SnapshotLayerKind.ROADS,
                source_ref="synthetic:roads:v1",
            ),
        )
        if mode is RunMode.EXPANSION
        else ()
    )
    return TerritorySnapshot(
        snapshot_id=uuid.UUID("00000000-0000-0000-0000-000000000101"),
        project=ProjectRef(
            project_id=uuid.UUID("00000000-0000-0000-0000-000000000201")
        ),
        settings=ProjectSettings(working_srid=WORKING_SRID),
        boundary=SnapshotLayerRef(
            kind=SnapshotLayerKind.BOUNDARY,
            source_ref="synthetic:boundary:v1",
        ),
        roads=roads,
    )


def _context(mode: RunMode) -> RunContext:
    return RunContext(
        run_id=uuid.UUID("00000000-0000-0000-0000-000000000301"),
        mode=mode,
        seed=2026,
        working_srid=WORKING_SRID,
        config_refs=(ConfigRef(name="generation", ref="synthetic:generation:v1"),),
        correlation=CorrelationMetadata(correlation_id="roads-stage-test"),
    )


def _upstream(snapshot: TerritorySnapshot, context: RunContext):
    grid = SuitabilityGridSpec(
        working_srid=WORKING_SRID,
        bounds=(0.0, 0.0, 6.0, 6.0),
        width=6,
        height=6,
    )
    constraints = ConstraintMaskStage().execute(
        snapshot=snapshot,
        context=context,
        stage_input=ConstraintMaskStageInput(
            grid=grid,
            boundary=HardExclusionBoundary(
                geometry=box(*grid.bounds),
                working_srid=WORKING_SRID,
            ),
        ),
        config=ConstraintMaskStageConfig(),
    )
    suitability = SuitabilityStage(factors=(ConstantFactor(),)).execute(
        snapshot=snapshot,
        context=context,
        stage_input=SuitabilityStageInput(
            grid=grid,
            hard_mask=constraints.output,
        ),
        config=SuitabilityStageConfig(
            suitability=SuitabilityConfig(
                version="1",
                factors=(
                    SuitabilityFactorConfig(
                        code="constant",
                        weight=1.0,
                        normalization=SuitabilityNormalization.IDENTITY,
                    ),
                ),
                thresholds=SuitabilityThresholds(minimum_score=0.0),
            )
        ),
    )
    zoning = ZoningStage(
        constraint_engine=RegisteredConstraintEngine(ConstraintRegistry())
    ).execute(
        snapshot=snapshot,
        context=context,
        stage_input=ZoningStageInput(
            suitability=suitability.output,
            developable_area=box(*grid.bounds),
        ),
        config=ZoningStageConfig(
            zoning=ZoningConfig(
                version="1",
                zones=tuple(
                    ZoneClassConfig(
                        zone_class=zone_class,
                        target_share=0.25,
                        minimum_area_m2=0.1,
                    )
                    for zone_class in ZoneClass
                ),
            ),
            seed_count=4,
            max_refinement_iterations=20,
        ),
    )
    return constraints.output, suitability.output, zoning.output


def _config(*, expansion: bool) -> RoadStageConfig:
    return RoadStageConfig(
        endpoint_snapping=EndpointRoadSnappingPolicy(tolerance_m=0.05),
        anchor_policy=CandidateRoadAnchorPolicy(
            max_candidates=5,
            max_sampled_cells=36,
        ),
        least_cost_policy=LeastCostConnectorPolicy(max_visited_cells=5_000),
        validation_policy=RoadValidationPolicy(
            max_component_count=1,
            max_dead_end_ratio=1.0,
        ),
        fixed_attachment_policy=(
            FixedNetworkAttachmentPolicy(max_distance_m=20.0)
            if expansion
            else None
        ),
    )


def test_from_scratch_road_stage_builds_generated_graph_without_fixed_state() -> None:
    snapshot = _snapshot(RunMode.FROM_SCRATCH)
    context = _context(RunMode.FROM_SCRATCH)
    hard_mask, suitability, zoning = _upstream(snapshot, context)

    result = RoadStage().execute(
        snapshot=snapshot,
        context=context,
        stage_input=RoadStageInput(
            zoning=zoning,
            suitability=suitability,
            hard_mask=hard_mask,
        ),
        config=_config(expansion=False),
    )

    assert result.output.graph.edges
    assert all(not edge.is_fixed for edge in result.output.graph.edges)
    assert result.output.fixed_attachment is None
    assert result.output.metrics.generated_length_m > 0.0
    assert {'roads.geometry_proximity', 'roads.junction_quality'} <= {
        diagnostic.code for diagnostic in result.diagnostics
    }

    repeated = RoadStage().execute(
        snapshot=snapshot,
        context=context,
        stage_input=RoadStageInput(
            zoning=zoning,
            suitability=suitability,
            hard_mask=hard_mask,
        ),
        config=_config(expansion=False),
    )
    assert repeated.fingerprint == result.fingerprint


def test_expansion_road_stage_preserves_fixed_roads_and_attaches_generated_components() -> None:
    snapshot = _snapshot(RunMode.EXPANSION)
    context = _context(RunMode.EXPANSION)
    hard_mask, suitability, zoning = _upstream(snapshot, context)

    result = RoadStage().execute(
        snapshot=snapshot,
        context=context,
        stage_input=RoadStageInput(
            zoning=zoning,
            suitability=suitability,
            hard_mask=hard_mask,
            fixed_roads=(
                FixedRoadStageInput(
                    road=SemanticRoad(
                        road_id="fixed:main",
                        geometry=LineString(((0.0, 0.0), (6.0, 0.0))),
                    ),
                    existing_class="primary",
                ),
            ),
        ),
        config=_config(expansion=True),
    )

    assert result.output.fixed_attachment is not None
    assert result.output.fixed_attachment.complete is True
    assert any(edge.is_fixed for edge in result.output.graph.edges)
    assert any(not edge.is_fixed for edge in result.output.graph.edges)
    assert result.output.validation.diagnostics.component_count == 1
    classified = {item.road_id: item for item in result.output.classification.roads}
    assert classified["fixed:main"].road_class == "primary"


def test_road_routing_includes_vector_obstacles_without_mutating_upstream() -> None:
    snapshot = _snapshot(RunMode.FROM_SCRATCH)
    context = _context(RunMode.FROM_SCRATCH)
    hard_mask, suitability, zoning = _upstream(snapshot, context)
    obstacle = box(2.1, 2.1, 2.2, 2.2)
    value = RoadStageInput(
        zoning=zoning, suitability=suitability, hard_mask=hard_mask,
        forbidden_geometries=(obstacle,),
    )
    config = _config(expansion=False)
    routing, mask = _routing_inputs(value, config.validation_policy)
    assert mask.excluded_count == hard_mask.excluded_count + 1
    assert mask.excluded[3, 2]
    assert not routing.valid_mask[3, 2]
    assert routing.scores[3, 2] == 0
    assert suitability.valid_mask[3, 2]
    assert not hard_mask.excluded[3, 2]
    result = RoadStage().execute(
        snapshot=snapshot, context=context, stage_input=value, config=config,
    )
    assert result.output.graph.edges
    assert all(not edge.geometry.intersects(obstacle) for edge in result.output.graph.edges)


def test_final_road_guard_preserves_source_and_recalculates_connectivity() -> None:
    fixed = LineString(((0, 0), (1, 0)))
    crossing = LineString(((1, 0), (3, 0)))
    safe = LineString(((3, 0), (4, 0)))
    generated = WorldStateContract.generated_for(_context(RunMode.EXPANSION).run_id)
    graph = RoadGraphBuilder(working_srid=WORKING_SRID).build((
        RoadGraphInput(NodedRoad("fixed", (fixed,)), WorldStateContract.fixed_source()),
        RoadGraphInput(NodedRoad("generated:crossing", (crossing,)), generated),
        RoadGraphInput(NodedRoad("generated:safe", (safe,)), generated),
    ))
    obstacle = box(0.5, -0.1, 2, 0.1)
    assert graph.diagnostics.component_count == 1
    retained, removed = _remove_forbidden_generated_edges(graph, (obstacle,))
    assert removed == 1
    assert retained.diagnostics.component_count == 2
    assert {edge.road_id for edge in retained.edges} == {"fixed", "generated:safe"}
    assert next(edge for edge in retained.edges if edge.is_source).geometry.equals(fixed)
    assert all(
        not edge.geometry.intersects(obstacle) for edge in retained.edges if not edge.is_source
    )


def _refinement_graph(
    *roads: tuple[str, LineString, bool],
) -> tuple[RoadGraph, dict[str, SemanticRoad]]:
    inputs = tuple(
        RoadGraphInput(
            NodedRoad(road_id=key, parts=(line,)),
            WorldStateContract.fixed_source() if fixed
            else WorldStateContract.generated_for(_context(RunMode.FROM_SCRATCH).run_id),
        )
        for key, line, fixed in roads
    )
    return (
        RoadGraphBuilder(working_srid=WORKING_SRID).build(inputs),
        {key: SemanticRoad(road_id=key, geometry=line) for key, line, _ in roads},
    )


def test_vector_refinement_removes_grid_steps_without_moving_junctions() -> None:
    context = _context(RunMode.FROM_SCRATCH)
    _, suitability, _ = _upstream(_snapshot(context.mode), context)
    step = LineString(((0.5, 0.5), (1.5, 0.5), (1.5, 1.5), (2.5, 1.5), (2.5, 2.5)))
    fixed = LineString(((2.5, 2.5), (5.5, 2.5)))
    graph, semantics = _refinement_graph(("step", step, False), ("fixed", fixed, True))
    result = refine_road_geometry(
        graph, suitability=suitability, forbidden=(), semantics=semantics, cell_fraction=0.75,
    )
    assert result.simplified_edges == 1
    assert result.removed_vertices == 3
    assert result.graph.nodes == graph.nodes
    assert result.graph.diagnostics.component_count == graph.diagnostics.component_count
    assert result.graph.diagnostics.total_length_m < graph.diagnostics.total_length_m
    assert next(e for e in result.graph.edges if e.is_source).geometry.equals_exact(fixed, 0)
    assert refine_road_geometry(
        graph, suitability=suitability, forbidden=(), semantics=semantics, cell_fraction=0,
    ).graph == graph


def test_vector_refinement_does_not_create_crossing_or_cross_obstacle() -> None:
    context = _context(RunMode.FROM_SCRATCH)
    _, suitability, _ = _upstream(_snapshot(context.mode), context)
    step = LineString(((0.5, 0.5), (1.5, 0.5), (1.5, 1.5), (2.5, 1.5), (2.5, 2.5)))
    crossing = LineString(((0.9, 1.1), (1.1, 0.9)))
    graph, semantics = _refinement_graph(("step", step, False), ("fixed", crossing, True))
    result = refine_road_geometry(
        graph, suitability=suitability, forbidden=(), semantics=semantics, cell_fraction=0.75,
    )
    assert result.rejected_intersections == 1
    assert result.graph.edges == graph.edges

    graph, semantics = _refinement_graph(("step", step, False))
    result = refine_road_geometry(
        graph, suitability=suitability, forbidden=(box(0.9, 0.9, 1.1, 1.1),),
        semantics=semantics, cell_fraction=0.75,
    )
    assert result.rejected_constraints == 1
    assert result.graph.edges == graph.edges


def test_vector_refinement_removes_only_geometrically_identical_same_grade_duplicates() -> None:
    context = _context(RunMode.FROM_SCRATCH)
    _, suitability, _ = _upstream(_snapshot(context.mode), context)
    straight = LineString(((0.5, 0.5), (2.5, 0.5)))
    redundant = LineString(((2.5, 0.5), (1.5, 0.5), (0.5, 0.5)))
    parallel = LineString(((0.5, 0.5), (1.5, 1.5), (2.5, 0.5)))
    graph, semantics = _refinement_graph(
        ("fixed", straight, True), ("duplicate", redundant, False), ("parallel", parallel, False),
    )
    result = refine_road_geometry(
        graph, suitability=suitability, forbidden=(), semantics=semantics, cell_fraction=0.75,
    )
    assert result.duplicate_edges == 1
    assert {edge.road_id for edge in result.graph.edges} == {"fixed", "parallel"}
    assert result.graph.nodes == graph.nodes
    assert result.graph.diagnostics.component_count == 1


def test_vector_refinement_respects_excluded_raster_cells() -> None:
    context = _context(RunMode.FROM_SCRATCH)
    _, suitability, _ = _upstream(_snapshot(context.mode), context)
    # Original route goes below and to the right of the excluded cell;
    # a shortcut intersects its closed square at a corner.
    step = LineString(((0.5, 0.5), (1.5, 0.5), (1.5, 1.5), (2.5, 1.5), (2.5, 2.5)))
    graph, semantics = _refinement_graph(("step", step, False))
    excluded = suitability.hard_excluded_mask.copy()
    excluded[4, 0] = True
    valid = suitability.valid_mask & ~excluded
    constrained = replace(
        suitability, hard_excluded_mask=excluded, valid_mask=valid,
        scores=np.where(valid, suitability.scores, 0.0),
    )
    result = refine_road_geometry(
        graph, suitability=constrained, forbidden=(), semantics=semantics, cell_fraction=0.75,
    )
    assert result.rejected_constraints == 1
    assert result.graph.edges == graph.edges


def test_straight_routes_remove_long_raster_staircase_before_noding() -> None:
    context = _context(RunMode.FROM_SCRATCH)
    _, suitability, _ = _upstream(_snapshot(context.mode), context)
    line = LineString(((0.5, 0.5), (1.5, 0.5), (2.5, 1.5), (3.5, 1.5), (5.5, 3.5)))
    road = SemanticRoad("generated:staircase", line)
    result = straighten_generated_routes(
        (road,), suitability=suitability, forbidden=(), suitability_penalty_weight=1,
    )
    assert result.changed_routes == 1
    assert result.removed_vertices == 3
    assert result.roads[0].geometry.equals_exact(LineString((line.coords[0], line.coords[-1])), 0)
    assert result.refined_length_m < result.original_length_m
    assert result == straighten_generated_routes(
        (road,), suitability=suitability, forbidden=(), suitability_penalty_weight=1,
    )


def test_straight_routes_keep_detour_for_vector_and_raster_obstacles() -> None:
    context = _context(RunMode.FROM_SCRATCH)
    _, suitability, _ = _upstream(_snapshot(context.mode), context)
    line = LineString(((0.5, 0.5), (0.5, 4.5), (5.5, 4.5), (5.5, 0.5)))
    road = SemanticRoad("generated:detour", line)
    obstacle = box(2, 0, 4, 3)
    excluded = suitability.hard_excluded_mask.copy()
    excluded[3:6, 2:4] = True
    valid = suitability.valid_mask & ~excluded
    constrained = replace(
        suitability, hard_excluded_mask=excluded, valid_mask=valid,
        scores=np.where(valid, suitability.scores, 0.0),
    )
    for raster, forbidden in ((suitability, (obstacle,)), (constrained, ())):
        result = straighten_generated_routes(
            (road,), suitability=raster, forbidden=forbidden, suitability_penalty_weight=1,
        )
        geometry = result.roads[0].geometry
        assert not geometry.intersects(obstacle)
        assert geometry.length >= 5.0


def test_straight_routes_do_not_replace_cheaper_suitability_detour() -> None:
    context = _context(RunMode.FROM_SCRATCH)
    _, suitability, _ = _upstream(_snapshot(context.mode), context)
    line = LineString(((0.5, 2.5), (0.5, 3.5), (5.5, 3.5), (5.5, 2.5)))
    scores = suitability.scores.copy()
    scores[3, 1:5] = 0.2
    weighted = replace(suitability, scores=scores)
    result = straighten_generated_routes(
        (SemanticRoad("generated:cost", line),), suitability=weighted,
        forbidden=(), suitability_penalty_weight=10,
    )
    assert result.roads[0].geometry.length > 5


def test_reuse_existing_street_removes_nearby_bypass_preserves_source_and_nodes() -> None:
    main = LineString(((0, 0), (100, 0)))
    first = LineString(((0, 0), (50, 5)))
    second = LineString(((50, 5), (100, 0)))
    graph, _ = _refinement_graph(
        ("fixed", main, True), ("first", first, False), ("second", second, False),
    )
    result = reuse_existing_streets(
        graph, ground_source_ids=frozenset({"fixed"}),
        ground_generated_ids=frozenset({"first", "second"}),
        protected_points=(), protection_radius_m=1, corridor_radius_m=15,
    )
    assert result.removed_corridors == 1
    assert result.removed_edges == 2
    assert result.graph.diagnostics.component_count == 1
    assert len(result.graph.nodes) == 2
    assert result.graph.edges == tuple(edge for edge in graph.edges if edge.is_source)
    assert result.removed_length_m == first.length + second.length


def test_reuse_keeps_anchor_access_junction_and_distinct_corridor() -> None:
    main = LineString(((0, 0), (100, 0)))
    first = LineString(((0, 0), (50, 40)))
    second = LineString(((50, 40), (100, 0)))
    graph, _ = _refinement_graph(
        ("fixed", main, True), ("first", first, False), ("second", second, False),
    )
    for points, radius in (((), 15), ((Point(50, 40),), 100)):
        result = reuse_existing_streets(
            graph, ground_source_ids=frozenset({"fixed"}),
            ground_generated_ids=frozenset({"first", "second"}),
            protected_points=points, protection_radius_m=1, corridor_radius_m=radius,
        )
        assert result.graph == graph

    branched, _ = _refinement_graph(
        ("fixed", main, True), ("first", first, False), ("second", second, False),
        ("branch", LineString(((50, 40), (50, 60))), False),
    )
    result = reuse_existing_streets(
        branched, ground_source_ids=frozenset({"fixed"}),
        ground_generated_ids=frozenset({"first", "second", "branch"}),
        protected_points=(), protection_radius_m=1, corridor_radius_m=100,
    )
    assert result.graph == branched


def test_reuse_never_substitutes_an_ineligible_source_or_excessive_detour() -> None:
    fixed = LineString(((0, 0), (50, 100), (100, 0)))
    bypass = LineString(((0, 0), (100, 0)))
    graph, _ = _refinement_graph(("fixed", fixed, True), ("new", bypass, False))
    for ids in (frozenset(), frozenset({"fixed"})):
        result = reuse_existing_streets(
            graph, ground_source_ids=ids, ground_generated_ids=frozenset({"new"}),
            protected_points=(), protection_radius_m=1, corridor_radius_m=200,
        )
        assert result.graph == graph


def _access_anchor(key: str, x: float, y: float) -> CandidateRoadAnchor:
    return CandidateRoadAnchor(
        anchor_id=key, point=NetworkPoint(x_m=x, y_m=y),
        zone_class=ZoneClass.RESIDENTIAL, zoning_cell_index=0,
        raster_row=int(6 - y), raster_col=int(x), suitability_score=1.0,
    )


def test_source_anchor_screen_skips_only_close_unobstructed_anchors() -> None:
    context = _context(RunMode.EXPANSION)
    _, suitability, _ = _upstream(_snapshot(context.mode), context)
    graph, _ = _refinement_graph(
        ("fixed", LineString(((0.5, 0.5), (5.5, 0.5))), True),
        ("path", LineString(((0.5, 5.5), (5.5, 5.5))), True),
    )
    on_street = _access_anchor("on", 0.5, 0.5)
    nearby = _access_anchor("near", 1.5, 1.5)
    blocked = _access_anchor("blocked", 4.5, 1.5)
    far = _access_anchor("far", 3.5, 4.5)
    anchors = (on_street, nearby, blocked, far)
    result = screen_source_served_anchors(
        anchors, fixed_graph=graph, eligible_road_ids=frozenset({"fixed"}),
        suitability=suitability, forbidden=(box(4.2, 0.8, 4.8, 1.2),),
        access_radius_m=2.0,
    )
    assert result.served_ids == ("near", "on")
    assert result.remaining == (blocked, far)
    assert len(graph.edges) == 2

    # No eligible motor street, no screening, even on a source path.
    assert screen_source_served_anchors(
        anchors, fixed_graph=graph, eligible_road_ids=frozenset(),
        suitability=suitability, forbidden=(), access_radius_m=2.0,
    ).remaining == anchors


def test_source_anchor_screen_respects_raster_exclusions() -> None:
    context = _context(RunMode.EXPANSION)
    _, suitability, _ = _upstream(_snapshot(context.mode), context)
    graph, _ = _refinement_graph(
        ("fixed", LineString(((0.5, 0.5), (5.5, 0.5))), True),
    )
    excluded = suitability.hard_excluded_mask.copy()
    excluded[4, 2] = True
    valid = suitability.valid_mask & ~excluded
    constrained = replace(
        suitability, hard_excluded_mask=excluded, valid_mask=valid,
        scores=np.where(valid, suitability.scores, 0.0),
    )
    anchor = _access_anchor("blocked", 2.5, 2.5)
    result = screen_source_served_anchors(
        (anchor,), fixed_graph=graph, eligible_road_ids=frozenset({"fixed"}),
        suitability=constrained, forbidden=(), access_radius_m=2.0,
    )
    assert not result.served_ids
    assert result.remaining == (anchor,)


def test_expansion_street_first_keeps_sample_provenance_and_routes_only_unserved() -> None:
    snapshot = _snapshot(RunMode.EXPANSION)
    context = _context(RunMode.EXPANSION)
    hard_mask, suitability, zoning = _upstream(snapshot, context)
    fixed = (
        FixedRoadStageInput(SemanticRoad("fixed:lower",
            LineString(((0.5, 0.5), (5.5, 0.5)))), "residential"),
        FixedRoadStageInput(SemanticRoad("fixed:middle",
            LineString(((0.5, 3.0), (5.5, 3.0)))), "residential"),
        FixedRoadStageInput(SemanticRoad("fixed:upper",
            LineString(((0.5, 5.5), (5.5, 5.5)))), "residential"),
        FixedRoadStageInput(SemanticRoad("fixed:cross",
            LineString(((0.5, 0.5), (0.5, 5.5)))), "residential"),
    )
    config = replace(_config(expansion=True), screen_existing_street_access=True)
    value = RoadStageInput(zoning=zoning, suitability=suitability, hard_mask=hard_mask,
                           fixed_roads=fixed)
    result = RoadStage().execute(
        snapshot=snapshot, context=context, stage_input=value, config=config,
    )
    output = result.output
    assert output.anchors.anchors
    assert set(output.source_served_anchor_ids) == {
        anchor.anchor_id for anchor in output.anchors.anchors
    }
    assert not output.baseline.anchor_ids
    assert not output.growth.added_edges
    assert output.graph.diagnostics.component_count == 1
    assert output.metrics.generated_length_m == 0
    assert all(edge.is_fixed for edge in output.graph.edges)
    assert any(d.code == "roads.existing_anchor_access" for d in result.diagnostics)
    repeated = RoadStage().execute(
        snapshot=snapshot, context=context, stage_input=value, config=config,
    )
    assert repeated.fingerprint == result.fingerprint


def test_utility_graph_nodes_baseline_at_existing_street_intersections() -> None:
    context = _context(RunMode.EXPANSION)
    hard, suitability, _ = _upstream(_snapshot(context.mode), context)
    anchors = (
        _access_anchor("a", 0.5, 0.5),
        _access_anchor("b", 0.5, 5.5),
        _access_anchor("c", 5.5, 0.5),
        _access_anchor("d", 5.5, 5.5),
    )
    baseline = MSTBaselineConnector().connect(
        anchors=anchors, suitability=suitability, hard_mask=hard,
    )
    assert {frozenset((edge.start_anchor_id, edge.target_anchor_id))
            for edge in baseline.edges} == {
        frozenset(("a", "b")), frozenset(("a", "c")), frozenset(("b", "d")),
    }
    fixed, _ = _refinement_graph(
        ("street", LineString(((3.5, 0.5), (3.5, 5.5))), True),
    )
    kwargs = dict(
        fixed_graph=fixed, baseline=baseline, context=context, config=_config(expansion=True),
    )
    utility = RoadStage._existing_utility_graph(
        **kwargs, eligible_ids=frozenset({"street"}), forbidden=(),
    )
    assert utility is not None
    assert _physical_anchor_distances(utility, anchors)[("c", "d")] == 9.0
    assert sum(edge.length_m for edge in utility.edges if edge.is_fixed) == 5.0
    assert RoadStage._existing_utility_graph(
        **kwargs, eligible_ids=frozenset(), forbidden=(),
    ) is None
    assert RoadStage._existing_utility_graph(
        **kwargs, eligible_ids=frozenset({"street"}), forbidden=(box(3, 2, 4, 3),),
    ) is None
