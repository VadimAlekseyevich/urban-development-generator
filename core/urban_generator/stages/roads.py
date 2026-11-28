from __future__ import annotations

from dataclasses import dataclass, replace
from math import fsum, isfinite

import numpy as np
from shapely.geometry import LineString, MultiLineString, Point, box
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from core.urban_generator.domain import (
    RunContext,
    RunMode,
    StageDiagnostic,
    StageDiagnosticLevel,
    StageFingerprint,
    StageResult,
    TerritorySnapshot,
    WorldStateContract,
    build_stage_fingerprint,
    require_stage_input,
)
from core.urban_generator.roads import (
    AnchorConnectivityResult,
    CandidateRoadAnchorPolicy,
    CandidateRoadAnchorResult,
    CandidateRoadAnchorSampler,
    LeastCostConnectorPolicy,
    MSTBaselineConnector,
    MSTBaselineConnectorPolicy,
    RoadClassificationOrigin,
    RoadClassificationPolicy,
    RoadClassificationResult,
    RoadClassificationSubject,
    RoadGraph,
    RoadGraphBuilder,
    RoadGraphCleaner,
    RoadGraphCleanupPolicy,
    RoadGraphInput,
    RoadGrowthIntent,
    RoadMetrics,
    RoadMetricsCalculator,
    RoadMetricsPolicy,
    RoadNetworkValidator,
    RoadValidationPolicy,
    RoadValidationResult,
    RuleBasedRoadClassifier,
    RuleBasedRoadGrower,
    RuleBasedRoadGrowthPolicy,
    RuleBasedRoadGrowthResult,
    SemanticNoder,
    SemanticRoad,
)
from core.urban_generator.roads.endpoint_snapping import (
    EndpointRoadSnapper,
    EndpointRoadSnappingPolicy,
)
from core.urban_generator.roads.fixed_network_attachment import (
    FixedNetworkAttachmentConnector,
    FixedNetworkAttachmentPolicy,
    FixedNetworkAttachmentResult,
    propose_component_links_detailed,
)
from core.urban_generator.roads.geometry_refinement import (
    refine_road_geometry,
    straighten_generated_routes,
)
from core.urban_generator.roads.road_quality import measure_road_geometry
from core.urban_generator.roads.semantic_noding import NodedRoad, _split_at_projected_points
from core.urban_generator.roads.street_reuse import (
    LOCAL_ACCESS_CLASSES,
    SourceAnchorScreen,
    StreetReuseResult,
    reuse_existing_streets,
    screen_source_served_anchors,
)
from core.urban_generator.stages.catalog import ROADS_STAGE, ZONING_STAGE
from core.urban_generator.stages.zoning import ZoningStageOutput
from core.urban_generator.suitability import (
    HardExclusionBoundary,
    HardExclusionGeometryLayer,
    HardExclusionMask,
    WeightedSuitabilityResult,
    build_hard_exclusion_mask,
)


@dataclass(frozen=True, slots=True)
class FixedRoadStageInput:
    road: SemanticRoad
    existing_class: str

    def __post_init__(self) -> None:
        if not isinstance(self.road, SemanticRoad):
            raise TypeError("fixed road must be a SemanticRoad")
        if not isinstance(self.existing_class, str) or not self.existing_class.strip():
            raise ValueError("existing_class must be a non-empty string")


@dataclass(frozen=True, slots=True)
class RoadStageInput:
    zoning: ZoningStageOutput
    suitability: WeightedSuitabilityResult
    hard_mask: HardExclusionMask
    fixed_roads: tuple[FixedRoadStageInput, ...] = ()
    forbidden_geometries: tuple[BaseGeometry, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.fixed_roads, tuple):
            raise TypeError("fixed_roads must be an immutable tuple")
        if any(not isinstance(item, FixedRoadStageInput) for item in self.fixed_roads):
            raise TypeError("fixed_roads must contain FixedRoadStageInput values")
        if not isinstance(self.forbidden_geometries, tuple):
            raise TypeError("forbidden_geometries must be an immutable tuple")


@dataclass(frozen=True, slots=True)
class RoadStageConfig:
    endpoint_snapping: EndpointRoadSnappingPolicy
    anchor_policy: CandidateRoadAnchorPolicy = CandidateRoadAnchorPolicy()
    least_cost_policy: LeastCostConnectorPolicy = LeastCostConnectorPolicy()
    mst_policy: MSTBaselineConnectorPolicy = MSTBaselineConnectorPolicy()
    growth_policy: RuleBasedRoadGrowthPolicy = RuleBasedRoadGrowthPolicy()
    classification_policy: RoadClassificationPolicy = RoadClassificationPolicy()
    cleanup_policy: RoadGraphCleanupPolicy = RoadGraphCleanupPolicy()
    validation_policy: RoadValidationPolicy = RoadValidationPolicy()
    metrics_policy: RoadMetricsPolicy = RoadMetricsPolicy()
    fixed_attachment_policy: FixedNetworkAttachmentPolicy | None = None
    geometry_simplification_cell_fraction: float = 0.0
    straighten_routes_before_noding: bool = False
    reuse_existing_street_corridors: bool = False
    screen_existing_street_access: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.endpoint_snapping, EndpointRoadSnappingPolicy):
            raise TypeError("endpoint_snapping must be EndpointRoadSnappingPolicy")
        if not isinstance(self.straighten_routes_before_noding, bool):
            raise TypeError("straighten_routes_before_noding must be bool")
        if not isinstance(self.reuse_existing_street_corridors, bool):
            raise TypeError("reuse_existing_street_corridors must be bool")
        if not isinstance(self.screen_existing_street_access, bool):
            raise TypeError("screen_existing_street_access must be bool")
        fraction = self.geometry_simplification_cell_fraction
        if isinstance(fraction, bool) or not isfinite(fraction) or not 0 <= fraction <= 1:
            raise ValueError("geometry_simplification_cell_fraction must be between 0 and 1")
        expected = (
            ("anchor_policy", CandidateRoadAnchorPolicy),
            ("least_cost_policy", LeastCostConnectorPolicy),
            ("mst_policy", MSTBaselineConnectorPolicy),
            ("growth_policy", RuleBasedRoadGrowthPolicy),
            ("classification_policy", RoadClassificationPolicy),
            ("cleanup_policy", RoadGraphCleanupPolicy),
            ("validation_policy", RoadValidationPolicy),
            ("metrics_policy", RoadMetricsPolicy),
        )
        for field_name, expected_type in expected:
            if not isinstance(getattr(self, field_name), expected_type):
                raise TypeError(f"{field_name} must be {expected_type.__name__}")
        if (
            self.fixed_attachment_policy is not None
            and not isinstance(
                self.fixed_attachment_policy,
                FixedNetworkAttachmentPolicy,
            )
        ):
            raise TypeError(
                "fixed_attachment_policy must be FixedNetworkAttachmentPolicy or None"
            )


@dataclass(frozen=True, slots=True)
class RoadStageOutput:
    anchors: CandidateRoadAnchorResult
    baseline: AnchorConnectivityResult
    growth: RuleBasedRoadGrowthResult
    fixed_attachment: FixedNetworkAttachmentResult | None
    graph: RoadGraph
    classification: RoadClassificationResult
    validation: RoadValidationResult
    metrics: RoadMetrics
    # Sampled anchors remain available for provenance; baseline/growth route
    # only the anchors not served by existing streets in the street-first profile.
    source_served_anchor_ids: tuple[str, ...] = ()


class RoadStage:
    """Compose the existing S06 road capabilities behind the canonical Stage contract."""

    name = ROADS_STAGE
    version = "1.0.0"
    dependencies = (ZONING_STAGE,)

    def validate_input(self, value: object) -> RoadStageInput:
        return require_stage_input(value, RoadStageInput, stage_name=self.name)

    def execute(
        self,
        *,
        snapshot: TerritorySnapshot,
        context: RunContext,
        stage_input: RoadStageInput,
        config: RoadStageConfig,
    ) -> StageResult[RoadStageOutput]:
        value = self.validate_input(stage_input)
        if not isinstance(config, RoadStageConfig):
            raise TypeError("roads config must be RoadStageConfig")
        self._validate_alignment(
            snapshot=snapshot,
            context=context,
            value=value,
            config=config,
        )

        working_srid = context.working_srid
        fixed_by_id = {item.road.road_id: item for item in value.fixed_roads}
        fixed_semantic = tuple(item.road for item in value.fixed_roads)
        fixed_graph = self._build_graph(
            roads=fixed_semantic,
            states={
                road.road_id: WorldStateContract.fixed_source()
                for road in fixed_semantic
            },
            working_srid=working_srid,
            endpoint_policy=config.endpoint_snapping,
            cleanup_policy=config.cleanup_policy,
        )

        routing_suitability, routing_mask = _routing_inputs(value, config.validation_policy)
        anchors = CandidateRoadAnchorSampler().sample(
            partition=value.zoning.partition,
            assignment=value.zoning.assignment,
            suitability=routing_suitability,
            policy=config.anchor_policy,
        )
        eligible_ids = frozenset(
            key for key, item in fixed_by_id.items()
            if item.road.layer == 0 and not item.road.bridge and not item.road.tunnel
            and item.existing_class.lower() in LOCAL_ACCESS_CLASSES
        )
        screened = SourceAnchorScreen(anchors.anchors)
        access_radius = min(20.0, 2 * min(
            routing_suitability.grid.cell_width_m, routing_suitability.grid.cell_height_m,
        ))
        if (
            context.mode is RunMode.EXPANSION and fixed_graph is not None
            and config.screen_existing_street_access
        ):
            screened = screen_source_served_anchors(
                anchors.anchors, fixed_graph=fixed_graph, eligible_road_ids=eligible_ids,
                suitability=routing_suitability, forbidden=value.forbidden_geometries,
                access_radius_m=access_radius,
            )
        routing_anchors = screened.remaining
        baseline = MSTBaselineConnector(policy=config.mst_policy).connect(
            anchors=routing_anchors,
            suitability=routing_suitability,
            hard_mask=routing_mask,
            pair_policy=config.least_cost_policy,
        )
        utility_graph = None
        if (
            context.mode is RunMode.EXPANSION and fixed_graph is not None
            and config.growth_policy.use_existing_network_utility and eligible_ids
            and config.growth_policy.minimum_detour_ratio is not None
        ):
            utility_graph = self._existing_utility_graph(
                fixed_graph=fixed_graph, eligible_ids=eligible_ids, baseline=baseline,
                context=context, config=config, forbidden=value.forbidden_geometries,
            )
        growth = RuleBasedRoadGrower(policy=config.growth_policy).grow(
            anchors=routing_anchors,
            baseline=baseline,
            suitability=routing_suitability,
            hard_mask=routing_mask,
            pair_policy=config.least_cost_policy,
            existing_network=utility_graph,
        )

        generated_roads, generated_origins, generated_growth_intents = (
            _generated_semantic_roads(baseline=baseline, growth=growth)
        )
        fixed_attachment: FixedNetworkAttachmentResult | None = None
        if (
            context.mode is RunMode.EXPANSION
            and fixed_graph is not None
            and routing_anchors
        ):
            assert config.fixed_attachment_policy is not None
            fixed_attachment = FixedNetworkAttachmentConnector(
                policy=config.fixed_attachment_policy
            ).attach(
                anchors=routing_anchors,
                connected_pairs=_connected_anchor_pairs(
                    baseline=baseline,
                    growth=growth,
                ),
                fixed_graph=fixed_graph,
                suitability=routing_suitability,
                hard_mask=routing_mask,
                pair_policy=config.least_cost_policy,
                extension_road_ids=eligible_ids,
                forbidden=value.forbidden_geometries,
            )
            for road_id, geometry in fixed_attachment.generated_geometries:
                generated_roads.append(
                    SemanticRoad(road_id=road_id, geometry=geometry)
                )
                generated_origins[road_id] = (
                    RoadClassificationOrigin.BASELINE_GENERATED
                )

        raw_generated = tuple(generated_roads)
        straightening = None
        straightening_fallback = False
        if config.straighten_routes_before_noding:
            straightening = straighten_generated_routes(
                raw_generated, suitability=routing_suitability,
                forbidden=value.forbidden_geometries,
                suitability_penalty_weight=config.least_cost_policy.suitability_penalty_weight,
            )
            generated_roads = list(straightening.roads)

        all_roads = fixed_semantic + tuple(generated_roads)
        states = {
            **{
                road.road_id: WorldStateContract.fixed_source()
                for road in fixed_semantic
            },
            **{
                road.road_id: WorldStateContract.generated_for(context.run_id)
                for road in generated_roads
            },
        }
        graph = self._build_graph(
            roads=all_roads,
            states=states,
            working_srid=working_srid,
            endpoint_policy=config.endpoint_snapping,
            cleanup_policy=config.cleanup_policy,
        )
        if graph is None:
            graph = RoadGraphBuilder(working_srid=working_srid).build(())

        graph, removed_crossings = _remove_forbidden_generated_edges(
            graph, value.forbidden_geometries,
        )

        # Recomputed intersections can eliminate incidental connectivity.
        # Compare the real graph against the raw routes; do not trade away
        # connectivity or accept more forbidden crossings for nicer geometry.
        if straightening is not None and straightening.changed_routes:
            raw_roads = fixed_semantic + raw_generated
            raw_graph = self._build_graph(
                roads=raw_roads, states=states, working_srid=working_srid,
                endpoint_policy=config.endpoint_snapping, cleanup_policy=config.cleanup_policy,
            )
            assert raw_graph is not None
            raw_graph, raw_removed = _remove_forbidden_generated_edges(
                raw_graph, value.forbidden_geometries,
            )
            if (
                graph.diagnostics.component_count > raw_graph.diagnostics.component_count
                or removed_crossings > raw_removed
            ):
                graph, removed_crossings = raw_graph, raw_removed
                all_roads = raw_roads
                straightening_fallback = True

        repairs: tuple[SemanticRoad, ...] = ()
        proposed_links = 0
        accepted_links = 0
        eligible_nodes: tuple[int, ...] = ()
        proposed_gaps = accepted_gaps = 0
        if context.mode is RunMode.EXPANSION and config.fixed_attachment_policy is not None:
            proposal = propose_component_links_detailed(
                graph=graph,
                ground_road_ids=frozenset(
                    road.road_id for road in all_roads
                    if road.layer == 0 and not road.bridge and not road.tunnel
                ),
                suitability=routing_suitability,
                hard_mask=routing_mask,
                policy=config.fixed_attachment_policy,
                pair_policy=config.least_cost_policy,
                forbidden=value.forbidden_geometries,
                extension_road_ids=eligible_ids,
            )
            links, eligible_nodes, access_cuts = (
                proposal.links, proposal.eligible_nodes, proposal.access_cuts,
            )
            proposed_gaps = len(proposal.aligned_gap_indices)
            proposed_links = len(links)
            if links:
                repairs = tuple(
                    SemanticRoad(road_id=f"generated:component_link:{index:04d}", geometry=line)
                    for index, line in enumerate(links)
                )
                retained_roads = _retained_semantic_roads(graph, all_roads, access_cuts)
                candidate = self._build_graph(
                    roads=retained_roads + repairs,
                    states={
                        **states,
                        **{
                            road.road_id: WorldStateContract.generated_for(context.run_id)
                            for road in repairs
                        },
                    },
                    working_srid=working_srid,
                    # The retained graph is already snapped; preserve exact
                    # access cuts and avoid reintroducing rejected road edges.
                    endpoint_policy=replace(config.endpoint_snapping, tolerance_m=0),
                    cleanup_policy=config.cleanup_policy,
                )
                assert candidate is not None
                candidate, rejected = _remove_forbidden_generated_edges(
                    candidate, value.forbidden_geometries,
                )
                # Never accept a repair that does not improve real topology.
                # Reject the batch if any edge was removed by the vector guard.
                if (
                    not rejected and
                    candidate.diagnostics.component_count < graph.diagnostics.component_count
                ):
                    graph = candidate
                    retained_ids = {edge.road_id for edge in graph.edges}
                    for road in repairs:
                        if road.road_id in retained_ids:
                            generated_origins[road.road_id] = (
                                RoadClassificationOrigin.BASELINE_GENERATED
                            )
                            accepted_links += 1
                    accepted_gaps = sum(
                        repairs[index].road_id in retained_ids
                        for index in proposal.aligned_gap_indices
                    )

        # Refine the actual final graph, not its visual representation. All downstream
        # stages (blocks, buildings, accessibility, metrics) consume this same geometry.
        road_semantics = {road.road_id: road for road in all_roads}
        road_semantics.update({road.road_id: road for road in repairs})
        before_length = graph.diagnostics.total_length_m
        refinement = refine_road_geometry(
            graph, suitability=routing_suitability, forbidden=value.forbidden_geometries,
            semantics=road_semantics, cell_fraction=config.geometry_simplification_cell_fraction,
        )
        graph = refinement.graph
        reuse = StreetReuseResult(graph)
        if context.mode is RunMode.EXPANSION and config.reuse_existing_street_corridors:
            ground = frozenset(
                road.road_id for road in road_semantics.values()
                if road.layer == 0 and not road.bridge and not road.tunnel
            )
            # Exclude pedestrian-only / unknown source classes from reuse.
            street_classes = {
                "motorway", "trunk", "primary", "secondary", "tertiary",
                "residential", "unclassified", "living_street", "service",
                "local", "collector", "arterial",
            }
            source_ids = frozenset(
                key for key, item in fixed_by_id.items()
                if key in ground and item.existing_class.lower() in street_classes
            )
            reuse = reuse_existing_streets(
                graph, ground_source_ids=source_ids,
                ground_generated_ids=ground.difference(fixed_by_id),
                protected_points=tuple(Point(anchor.point.x_m, anchor.point.y_m)
                                       for anchor in anchors.anchors),
                protection_radius_m=config.endpoint_snapping.tolerance_m + 1e-6,
                corridor_radius_m=min(20.0, 1.5 * min(
                    routing_suitability.grid.cell_width_m, routing_suitability.grid.cell_height_m,
                )),
            )
            graph = reuse.graph

        classification = _classify_final_graph(
            graph=graph,
            fixed_by_id=fixed_by_id,
            generated_origins=generated_origins,
            generated_growth_intents=generated_growth_intents,
            policy=config.classification_policy,
        )
        validation = RoadNetworkValidator(
            policy=config.validation_policy
        ).validate(
            graph=graph,
            forbidden_geometries=value.forbidden_geometries,
        )
        metrics = RoadMetricsCalculator(policy=config.metrics_policy).calculate(
            graph=graph,
            analysis_area_m2=value.zoning.partition.developable_area_m2,
        )
        output = RoadStageOutput(
            anchors=anchors,
            baseline=baseline,
            growth=growth,
            fixed_attachment=fixed_attachment,
            graph=graph,
            classification=classification,
            validation=validation,
            metrics=metrics,
            source_served_anchor_ids=screened.served_ids,
        )

        warnings: list[str] = []
        if removed_crossings:
            warnings.append(
                f"excluded {removed_crossings} generated edges crossing forbidden geometry"
            )
        if not validation.passed:
            warnings.append(
                f"road validation produced {len(validation.issues)} issue(s)"
            )
        if fixed_attachment is not None and not fixed_attachment.complete:
            warnings.append(
                "anchor attachment search did not attach every planned component"
            )
        level = (
            StageDiagnosticLevel.WARNING
            if warnings
            else StageDiagnosticLevel.INFO
        )
        message = (
            f"roads completed: {len(graph.nodes)} nodes, {len(graph.edges)} edges, "
            f"{validation.diagnostics.component_count} component(s); "
            f"road-only excluded cells: "
            f"{routing_mask.excluded_count - value.hard_mask.excluded_count}"
        )
        components = graph.diagnostics.components
        source_only = sum(item.source_edge_count == item.edge_count for item in components)
        generated_only = sum(item.source_edge_count == 0 for item in components)
        mixed = len(components) - source_only - generated_only
        message += (
            f"; source graph components: "
            f"{fixed_graph.diagnostics.component_count if fixed_graph else 0}"
            f"; final components: {source_only} source-only, "
            f"{mixed} mixed, {generated_only} generated-only"
        )
        degree_by_node: dict[str, int] = {}
        for edge in graph.edges:
            for node_id in (edge.source.node_id, edge.target.node_id):
                degree_by_node[node_id] = degree_by_node.get(node_id, 0) + 1
        message += (
            f"; baseline links: {sum(edge.connected for edge in baseline.edges)}, "
            f"growth links: {growth.diagnostics.added_edge_count}, "
            f"degree skips: {growth.diagnostics.degree_skipped_count}, "
            f"detour skips: {growth.diagnostics.detour_skipped_count}, "
            f"redundant routed links: {growth.diagnostics.redundant_route_count}; "
            f"graph maximum degree: {max(degree_by_node.values(), default=0)}, "
            f"nodes above degree 4: {sum(degree > 4 for degree in degree_by_node.values())}"
        )
        if straightening is not None:
            message += (
                f"; route straightening: {straightening.changed_routes} routes simplified, "
                f"{straightening.removed_vertices} vertices removed, "
                f"route length {straightening.original_length_m:.2f} -> "
                f"{straightening.refined_length_m:.2f} m; "
                f"topology fallback: {straightening_fallback}"
            )
        if config.geometry_simplification_cell_fraction > 0:
            message += (
                f"; vector refinement: {refinement.simplified_edges} edges simplified, "
                f"{refinement.removed_vertices} vertices removed, "
                f"{refinement.duplicate_edges} same-grade duplicates removed, "
                f"{refinement.rejected_constraints} constraint rejections, "
                f"{refinement.rejected_intersections} intersection rejections, "
                f"network length {before_length:.2f} -> "
                f"{refinement.graph.diagnostics.total_length_m:.2f} m"
            )
        reuse_diagnostics: tuple[StageDiagnostic, ...] = ()
        if config.reuse_existing_street_corridors and context.mode is RunMode.EXPANSION:
            reuse_diagnostics = (StageDiagnostic(
                code="roads.existing_street_reuse",
                message=(
                    f"Existing street reuse: {reuse.removed_corridors} corridors, "
                    f"{reuse.removed_edges} edges, {reuse.removed_length_m:.2f} m avoided; "
                    f"final network length {graph.diagnostics.total_length_m:.2f} m"
                ),
                level=StageDiagnosticLevel.INFO,
            ),)
        access_diagnostics: tuple[StageDiagnostic, ...] = ()
        if config.screen_existing_street_access and context.mode is RunMode.EXPANSION:
            access_diagnostics = (StageDiagnostic(
                code="roads.existing_anchor_access",
                message=(
                    f"Sampled {len(anchors.anchors)} road anchors; "
                    f"{len(screened.served_ids)} already served by nearby existing streets; "
                    f"{len(routing_anchors)} retained for routing; "
                    f"access radius {access_radius:.2f} m"
                ),
                level=StageDiagnosticLevel.INFO,
            ),)
        extension_diagnostics: tuple[StageDiagnostic, ...] = ()
        if (
            context.mode is RunMode.EXPANSION and config.fixed_attachment_policy is not None
            and config.fixed_attachment_policy.prefer_street_extensions
        ):
            extensions = (
                fixed_attachment.diagnostics.street_extension_count if fixed_attachment else 0
            )
            extension_diagnostics = (StageDiagnostic(
                code="roads.street_extensions",
                message=f"Preferred existing dead-end continuations: {extensions} proposed",
                level=StageDiagnosticLevel.INFO,
            ),)
        gap_diagnostics: tuple[StageDiagnostic, ...] = ()
        if (
            context.mode is RunMode.EXPANSION and config.fixed_attachment_policy is not None
            and config.fixed_attachment_policy.prefer_aligned_component_gaps
        ):
            gap_diagnostics = (StageDiagnostic(
                code="roads.aligned_component_gaps",
                message=(
                    f"Aligned gaps between disconnected existing streets: "
                    f"{accepted_gaps}/{proposed_gaps} accepted after graph rebuild"
                ),
                level=StageDiagnosticLevel.INFO,
            ),)
        utility_diagnostics: tuple[StageDiagnostic, ...] = ()
        if config.growth_policy.use_existing_network_utility:
            utility_diagnostics = (StageDiagnostic(
                code="roads.existing_network_utility",
                message=(
                    f"Existing network: {growth.diagnostics.existing_network_skipped_count} "
                    "optional links skipped before routing; "
                    f"utility graph available: {utility_graph is not None}"
                ),
                level=StageDiagnosticLevel.INFO,
            ),)
        quality = measure_road_geometry(graph, road_semantics)
        proximity = "unavailable (work limit reached)"
        if (
            quality.near_parallel_source_m is not None
            and quality.near_parallel_generated_m is not None
            and quality.near_parallel_any_m is not None
            and quality.exact_overlap_m is not None
        ):
            proximity = (
                f"source {quality.near_parallel_source_m:.2f} m, "
                f"generated {quality.near_parallel_generated_m:.2f} m, "
                f"combined {quality.near_parallel_any_m:.2f} m; "
                f"exact overlap {quality.exact_overlap_m:.2f} m"
            )
        quality_diagnostics = (
            StageDiagnostic(
                code="roads.geometry_proximity",
                message=(
                    "Ground road geometry (10 m / 15 deg): "
                    f"generated {quality.generated_ground_length_m:.2f} m; {proximity}"
                ),
                level=StageDiagnosticLevel.INFO,
            ),
            StageDiagnostic(
                code="roads.junction_quality",
                message=(
                    f"Ground junctions with generated arms: {quality.generated_junction_count}; "
                    f"acute angles below 30 deg: {quality.acute_generated_junction_count}; "
                    f"degree above 4: {quality.high_degree_generated_junction_count}"
                ),
                level=StageDiagnosticLevel.INFO,
            ),
        )
        if eligible_nodes:
            message += (
                f"; component links: {accepted_links}/{proposed_links} accepted; "
                f"eligible ground access points by pre-repair component: {eligible_nodes}"
            )
        if fixed_attachment is not None:
            attachment = fixed_attachment.diagnostics
            message += (
                f"; anchor attachments: {attachment.attached_component_count}/"
                f"{attachment.component_count}, {attachment.no_fixed_node_count} no target, "
                f"{attachment.no_path_count} no path, "
                f"{attachment.search_limit_reached_count} search limit"
            )
        if warnings:
            message += "; " + "; ".join(warnings)

        return StageResult(
            output=output,
            fingerprint=_fingerprint(
                snapshot=snapshot,
                context=context,
                config=config,
                output=output,
            ),
            diagnostics=(
                StageDiagnostic(
                    code="roads.completed",
                    message=message,
                    level=level,
                ),
                *reuse_diagnostics,
                *access_diagnostics,
                *extension_diagnostics,
                *gap_diagnostics,
                *utility_diagnostics,
                *quality_diagnostics,
            ),
        )

    @staticmethod
    def _validate_alignment(
        *,
        snapshot: TerritorySnapshot,
        context: RunContext,
        value: RoadStageInput,
        config: RoadStageConfig,
    ) -> None:
        working_srid = value.suitability.grid.working_srid
        if value.hard_mask.grid != value.suitability.grid:
            raise ValueError("road hard_mask must use exactly the suitability grid")
        if value.zoning.partition.working_srid != working_srid:
            raise ValueError("road zoning and suitability working_srid must match")
        if snapshot.settings.working_srid != working_srid:
            raise ValueError("road working_srid must match snapshot")
        if context.working_srid != working_srid:
            raise ValueError("road working_srid must match run context")

        fixed_ids = tuple(item.road.road_id for item in value.fixed_roads)
        if len(fixed_ids) != len(set(fixed_ids)):
            raise ValueError("fixed road ids must be unique")
        if any(road_id.startswith("generated:") for road_id in fixed_ids):
            raise ValueError("fixed road ids must not use the generated: namespace")

        if context.mode is RunMode.FROM_SCRATCH and value.fixed_roads:
            raise ValueError("FROM_SCRATCH road stage must not consume fixed roads")
        if context.mode is RunMode.EXPANSION:
            if snapshot.roads and not value.fixed_roads:
                raise ValueError(
                    "EXPANSION snapshot road refs require resolved fixed road inputs"
                )
            if value.fixed_roads and not snapshot.roads:
                raise ValueError(
                    "resolved fixed road inputs require fixed road refs in snapshot"
                )
            if value.fixed_roads and config.fixed_attachment_policy is None:
                raise ValueError(
                    "EXPANSION with fixed roads requires fixed_attachment_policy"
                )

    @staticmethod
    def _existing_utility_graph(
        *,
        fixed_graph: RoadGraph,
        eligible_ids: frozenset[str],
        baseline: AnchorConnectivityResult,
        context: RunContext,
        config: RoadStageConfig,
        forbidden: tuple[BaseGeometry, ...],
    ) -> RoadGraph | None:
        # Use the same semantic noder, but do not snap nearby endpoints to
        # invent a connection for an optional-road rejection. Exclude other
        # grades and unsuitable source classes from this auxiliary graph.
        if len(fixed_graph.edges) > 5_000 or len(baseline.anchor_ids) > 64:
            return None
        obstacles = STRtree(forbidden)
        roads = tuple(
            SemanticRoad(road_id=f"utility:source:{edge.edge_id}", geometry=edge.geometry)
            for edge in fixed_graph.edges
            if edge.is_fixed and edge.road_id in eligible_ids
            and not len(obstacles.query(edge.geometry, predicate="intersects"))
        )
        if not roads:
            return None
        baseline_roads = tuple(
            SemanticRoad(road_id=f"utility:baseline:{edge.edge_index}", geometry=geometry)
            for edge in baseline.edges
            if (geometry := edge.connection.geometry) is not None
            and not len(obstacles.query(geometry, predicate="intersects"))
        )
        return RoadStage._build_graph(
            roads=roads + baseline_roads,
            states={
                **{road.road_id: WorldStateContract.fixed_source() for road in roads},
                **{road.road_id: WorldStateContract.generated_for(context.run_id)
                   for road in baseline_roads},
            },
            working_srid=fixed_graph.working_crs.srid,
            endpoint_policy=replace(config.endpoint_snapping, tolerance_m=0),
            cleanup_policy=config.cleanup_policy,
        )

    @staticmethod
    def _build_graph(
        *,
        roads: tuple[SemanticRoad, ...],
        states: dict[str, WorldStateContract],
        working_srid: int,
        endpoint_policy: EndpointRoadSnappingPolicy,
        cleanup_policy: RoadGraphCleanupPolicy,
    ) -> RoadGraph | None:
        if not roads:
            return None
        snapped = EndpointRoadSnapper(
            working_srid=working_srid,
            policy=endpoint_policy,
        ).snap(roads)
        noded = SemanticNoder(working_srid=working_srid).node(snapped.roads)
        graph_inputs = tuple(
            RoadGraphInput(road=road, state=states[road.road_id])
            for road in noded.roads
        )
        graph = RoadGraphBuilder(working_srid=working_srid).build(graph_inputs)
        return RoadGraphCleaner(cleanup_policy).cleanup(graph).graph


def _routing_inputs(
    value: RoadStageInput, policy: RoadValidationPolicy,
) -> tuple[WeightedSuitabilityResult, HardExclusionMask]:
    """Add exact vector obstacles to the road-specific raster before routing.

    Keep the original territory suitability and zoning unchanged. The routing
    score and mask must agree, including for anchors and fixed-network access.
    """
    if not value.forbidden_geometries:
        return value.suitability, value.hard_mask
    grid = value.suitability.grid
    obstacles = build_hard_exclusion_mask(
        grid=grid,
        boundary=HardExclusionBoundary(box(*grid.bounds), grid.working_srid),
        geometry_layers=(HardExclusionGeometryLayer(
            code="roads.forbidden_geometry",
            geometries=value.forbidden_geometries,
            working_srid=grid.working_srid,
        ),),
        max_shapes=max(1, policy.max_forbidden_geometries),
    )
    excluded = value.hard_mask.excluded | obstacles.excluded
    mask = HardExclusionMask(
        grid=grid, excluded=excluded,
        source_codes=tuple(dict.fromkeys(
            (*value.hard_mask.source_codes, "roads.forbidden_geometry")
        )),
    )
    valid = value.suitability.valid_mask & ~excluded
    suitability = replace(
        value.suitability,
        valid_mask=valid,
        scores=np.where(valid, value.suitability.scores, 0.0),
        hard_excluded_mask=excluded,
    )
    return suitability, mask


def _remove_forbidden_generated_edges(
    graph: RoadGraph, forbidden: tuple[BaseGeometry, ...],
) -> tuple[RoadGraph, int]:
    """Last geometric guard after snapping and noding, before block generation.

    Only generated edges may be rejected. Rebuild connectivity from retained
    edges, so an omitted crossing can never be counted as a working connection.
    No source geometry is deleted and no validation threshold is relaxed.
    """
    if not forbidden:
        return graph, 0
    index = STRtree(forbidden)
    parts: dict[str, list[LineString]] = {}
    states: dict[str, WorldStateContract] = {}
    removed = 0
    for edge in graph.edges:
        if not edge.is_source and len(index.query(edge.geometry, predicate="intersects")):
            removed += 1
            continue
        parts.setdefault(edge.road_id, []).append(edge.geometry)
        states[edge.road_id] = edge.state
    if not removed:
        return graph, 0
    retained = tuple(
        RoadGraphInput(NodedRoad(road_id=road_id, parts=tuple(parts[road_id])), states[road_id])
        for road_id in sorted(parts)
    )
    return RoadGraphBuilder(working_srid=graph.working_crs.srid).build(retained), removed


def _retained_semantic_roads(
    graph: RoadGraph,
    original: tuple[SemanticRoad, ...],
    access_cuts: dict[str, tuple[Point, ...]],
) -> tuple[SemanticRoad, ...]:
    """Re-node retained parts with explicit access cuts and original grade metadata."""
    parts: dict[str, list[LineString]] = {}
    for edge in graph.edges:
        points = access_cuts.get(edge.edge_id)
        pieces = (edge.geometry,)
        if points:
            unique = {(point.x, point.y): point for point in points}
            pieces = _split_at_projected_points(edge.geometry, tuple(unique.values()))
        parts.setdefault(edge.road_id, []).extend(pieces)
    return tuple(
        replace(road, geometry=MultiLineString(parts[road.road_id]))
        for road in original if road.road_id in parts
    )


def _generated_semantic_roads(
    *,
    baseline: AnchorConnectivityResult,
    growth: RuleBasedRoadGrowthResult,
) -> tuple[
    list[SemanticRoad],
    dict[str, RoadClassificationOrigin],
    dict[str, RoadGrowthIntent],
]:
    roads: list[SemanticRoad] = []
    origins: dict[str, RoadClassificationOrigin] = {}
    intents: dict[str, RoadGrowthIntent] = {}

    for edge in baseline.edges:
        if not edge.connected:
            continue
        assert edge.connection.geometry is not None
        road_id = f"generated:baseline:{edge.edge_index:06d}"
        roads.append(
            SemanticRoad(road_id=road_id, geometry=edge.connection.geometry)
        )
        origins[road_id] = RoadClassificationOrigin.BASELINE_GENERATED

    for attempt in growth.added_edges:
        assert attempt.connection.geometry is not None
        road_id = f"generated:growth:{attempt.attempt_index:06d}"
        roads.append(
            SemanticRoad(road_id=road_id, geometry=attempt.connection.geometry)
        )
        origins[road_id] = RoadClassificationOrigin.GROWTH_GENERATED
        intents[road_id] = attempt.intent

    return roads, origins, intents


def _connected_anchor_pairs(
    *,
    baseline: AnchorConnectivityResult,
    growth: RuleBasedRoadGrowthResult,
) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = [
        _canonical_anchor_pair(edge.start_anchor_id, edge.target_anchor_id)
        for edge in baseline.edges
        if edge.connected
    ]
    pairs.extend(
        _canonical_anchor_pair(
            attempt.start_anchor_id,
            attempt.target_anchor_id,
        )
        for attempt in growth.added_edges
    )
    return tuple(sorted(set(pairs)))


def _canonical_anchor_pair(first: str, second: str) -> tuple[str, str]:
    return (first, second) if first <= second else (second, first)


def _classify_final_graph(
    *,
    graph: RoadGraph,
    fixed_by_id: dict[str, FixedRoadStageInput],
    generated_origins: dict[str, RoadClassificationOrigin],
    generated_growth_intents: dict[str, RoadGrowthIntent],
    policy: RoadClassificationPolicy,
) -> RoadClassificationResult:
    lengths: dict[str, list[float]] = {}
    for edge in graph.edges:
        lengths.setdefault(edge.road_id, []).append(edge.length_m)

    subjects: list[RoadClassificationSubject] = []
    for road_id in sorted(lengths):
        if road_id in fixed_by_id:
            subjects.append(
                RoadClassificationSubject(
                    road_id=road_id,
                    origin=RoadClassificationOrigin.EXISTING,
                    existing_class=fixed_by_id[road_id].existing_class,
                    length_m=fsum(lengths[road_id]),
                )
            )
            continue

        origin = generated_origins.get(road_id)
        if origin is None:
            raise ValueError(
                f"generated road {road_id!r} has no classification provenance"
            )
        subjects.append(
            RoadClassificationSubject(
                road_id=road_id,
                origin=origin,
                length_m=fsum(lengths[road_id]),
                growth_intent=generated_growth_intents.get(road_id),
            )
        )

    return RuleBasedRoadClassifier(policy=policy).classify(tuple(subjects))


def _fingerprint(
    *,
    snapshot: TerritorySnapshot,
    context: RunContext,
    config: RoadStageConfig,
    output: RoadStageOutput,
) -> StageFingerprint:
    parts: list[str | bytes] = [
        RoadStage.name,
        RoadStage.version,
        str(snapshot.snapshot_id),
        str(context.seed),
        context.mode.value,
        repr(config),
    ]
    for anchor_id in output.source_served_anchor_ids:
        parts.extend(("source_served_anchor", anchor_id))
    for edge in output.graph.edges:
        parts.extend(
            (
                edge.edge_id,
                edge.road_id,
                edge.geometry.wkb,
                repr(edge.length_m),
                edge.state.origin.value,
                edge.state.ownership.value,
            )
        )
    for item in output.classification.roads:
        parts.extend((item.road_id, item.road_class, item.reason.value))
    parts.extend(
        (
            "validation:passed" if output.validation.passed else "validation:failed",
            repr(output.metrics.total_length_m),
            repr(output.metrics.generated_length_m),
        )
    )
    return build_stage_fingerprint(*parts)
