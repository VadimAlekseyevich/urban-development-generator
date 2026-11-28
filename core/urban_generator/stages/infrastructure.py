"""Canonical infrastructure Stage composed from the existing S10 algorithms."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, replace

from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from core.urban_generator.blocks import BlockZoneAssociationResult, PlanningParcel
from core.urban_generator.buildings import BuildingAreaSubject
from core.urban_generator.demography import DemographicDemandProfile
from core.urban_generator.domain import (
    ConfigError,
    NetworkBackend,
    NetworkPoint,
    RunContext,
    RunMode,
    StageDiagnostic,
    StageDiagnosticLevel,
    StageFingerprintWriter,
    StageResult,
    TerritorySnapshot,
    require_stage_input,
)
from core.urban_generator.infrastructure import (
    ExistingFacilityMappingRule,
    ExistingFacilitySourceRecord,
    ExistingInfrastructureAdapter,
    ExistingInfrastructureFacilityRef,
    ExistingInfrastructureFacilitySnapInput,
    ExistingInfrastructureResult,
    InfrastructureAccessibilityBatchResult,
    InfrastructureCandidateAccessibilityPolicy,
    InfrastructureCandidateGeometry,
    InfrastructureCandidateGeometryBuilder,
    InfrastructureCandidateGeometryDiagnostics,
    InfrastructureCandidateGeometryResult,
    InfrastructureCandidateRef,
    InfrastructureCandidateSiteGenerator,
    InfrastructureCandidateSiteResult,
    InfrastructureCandidateSnapInput,
    InfrastructureDemandRef,
    InfrastructureDemandSnapInput,
    InfrastructureFeasibilityRejectionReason,
    InfrastructureFeasibilityResult,
    InfrastructureGreedyPlacementPolicy,
    InfrastructureGreedyPlacementState,
    InfrastructureMetricsBuilder,
    InfrastructureMetricsResult,
    InfrastructureNetworkSnapBatchResult,
    InfrastructureNetworkSnapInput,
    InfrastructureNetworkSnapPolicy,
    InfrastructurePlacementSelectionStatus,
    InfrastructureServedDemand,
    InfrastructureSiteCandidate,
    InfrastructureType,
    UnmetDemandCalculator,
    UnmetDemandResult,
    apply_infrastructure_greedy_selection,
    calculate_infrastructure_candidate_benefits,
    compute_candidate_site_accessibility_batch,
    compute_existing_facility_accessibility_batch,
    initialize_infrastructure_greedy_placement_state,
    select_infrastructure_greedy_candidate,
    snap_infrastructure_network_batch,
    validate_infrastructure_candidate_feasibility,
)
from core.urban_generator.stages.catalog import (
    DEMOGRAPHY_STAGE,
    INFRASTRUCTURE_STAGE,
    ROADS_STAGE,
)

_MAX_TYPES = 16
_MAX_SPATIAL_INPUTS = 100_000


@dataclass(frozen=True, slots=True)
class InfrastructureStageConfig:
    infrastructure_types: tuple[InfrastructureType, ...]
    snap_policy: InfrastructureNetworkSnapPolicy
    mapping_rules: tuple[ExistingFacilityMappingRule, ...] = ()
    candidate_policy: InfrastructureCandidateAccessibilityPolicy = (
        InfrastructureCandidateAccessibilityPolicy()
    )
    placement_policy: InfrastructureGreedyPlacementPolicy = InfrastructureGreedyPlacementPolicy(
        max_facilities=200, max_iterations=200,
    )
    max_spatial_inputs: int = _MAX_SPATIAL_INPUTS
    skip_unmapped: bool = False
    design_school_buildings: bool = False
    school_campus_layout: bool = False

    def __post_init__(self) -> None:
        if (
            not isinstance(self.infrastructure_types, tuple)
            or not 1 <= len(self.infrastructure_types) <= _MAX_TYPES
            or any(not isinstance(item, InfrastructureType) for item in self.infrastructure_types)
        ):
            raise ValueError("infrastructure requires 1..16 explicit types")
        codes = tuple(item.code for item in self.infrastructure_types)
        if len(codes) != len(set(codes)):
            raise ValueError("infrastructure type codes must be unique")
        if not isinstance(self.mapping_rules, tuple) or any(
            not isinstance(item, ExistingFacilityMappingRule) for item in self.mapping_rules
        ):
            raise ValueError("invalid existing facility mapping rules")
        if not isinstance(self.snap_policy, InfrastructureNetworkSnapPolicy):
            raise TypeError("invalid infrastructure snap policy")
        if not isinstance(self.candidate_policy, InfrastructureCandidateAccessibilityPolicy):
            raise TypeError("invalid candidate accessibility policy")
        if not isinstance(self.placement_policy, InfrastructureGreedyPlacementPolicy):
            raise TypeError("invalid greedy placement policy")
        if type(self.max_spatial_inputs) is not int or not (
            1 <= self.max_spatial_inputs <= _MAX_SPATIAL_INPUTS
        ):
            raise ValueError("infrastructure spatial input limit out of range")
        if type(self.school_campus_layout) is not bool:
            raise ValueError("school_campus_layout must be boolean")
        if self.school_campus_layout and not self.design_school_buildings:
            raise ValueError("school campus layout requires school building design")
        if type(self.design_school_buildings) is not bool:
            raise ValueError("design_school_buildings must be boolean")
        if type(self.skip_unmapped) is not bool:
            raise ValueError("skip_unmapped must be boolean")


@dataclass(frozen=True, slots=True)
class InfrastructureStageInput:
    demand_profile: DemographicDemandProfile
    network: NetworkBackend
    blocks: BlockZoneAssociationResult
    parcels: tuple[PlanningParcel, ...] = ()
    buildings: tuple[BuildingAreaSubject, ...] = ()
    fixed_facilities: tuple[ExistingFacilitySourceRecord, ...] = ()
    fixed_building_footprints: tuple[BaseGeometry, ...] = ()
    reserved_school_sites: tuple[InfrastructureCandidateGeometry, ...] = ()
    site_obstacles: tuple[BaseGeometry, ...] = ()


@dataclass(frozen=True, slots=True)
class InfrastructureTypeStageOutput:
    infrastructure_type: InfrastructureType
    candidate_geometry: InfrastructureCandidateGeometryResult
    snaps: InfrastructureNetworkSnapBatchResult
    existing_accessibility: InfrastructureAccessibilityBatchResult
    candidate_accessibility: InfrastructureAccessibilityBatchResult
    placement: InfrastructureGreedyPlacementState


@dataclass(frozen=True, slots=True)
class InfrastructureStageOutput:
    existing: ExistingInfrastructureResult
    demand: UnmetDemandResult
    types: tuple[InfrastructureTypeStageOutput, ...]
    metrics: InfrastructureMetricsResult


def _point(geometry: BaseGeometry) -> NetworkPoint:
    anchor = geometry.representative_point()
    return NetworkPoint(x_m=float(anchor.x), y_m=float(anchor.y))


class InfrastructureStage:
    """Resolve bounded network service and generated facilities without persistence."""

    name = INFRASTRUCTURE_STAGE
    version = "1.0.0"
    dependencies = (DEMOGRAPHY_STAGE, ROADS_STAGE)

    def validate_input(self, value: object) -> InfrastructureStageInput:
        return require_stage_input(value, InfrastructureStageInput, stage_name=self.name)

    def execute(
        self, *, snapshot: TerritorySnapshot, context: RunContext,
        stage_input: InfrastructureStageInput, config: InfrastructureStageConfig,
    ) -> StageResult[InfrastructureStageOutput]:
        value = self.validate_input(stage_input)
        if not isinstance(config, InfrastructureStageConfig):
            raise TypeError("infrastructure requires InfrastructureStageConfig")
        if not isinstance(value.demand_profile, DemographicDemandProfile):
            raise TypeError("invalid demographic demand profile")
        if not isinstance(value.network, NetworkBackend):
            raise TypeError("infrastructure requires canonical NetworkBackend")
        if (
            not isinstance(value.blocks, BlockZoneAssociationResult)
            or not isinstance(value.parcels, tuple)
            or not isinstance(value.buildings, tuple)
            or not isinstance(value.fixed_facilities, tuple)
            or not isinstance(value.fixed_building_footprints, tuple)
            or not isinstance(value.reserved_school_sites, tuple)
            or not isinstance(value.site_obstacles, tuple)
        ):
            raise TypeError("infrastructure inputs must use canonical immutable spatial types")
        srid = context.working_srid
        if (
            snapshot.snapshot_id != context.run_id
            or snapshot.settings.working_srid != srid
            or value.network.snapshot.working_crs.srid != srid
            or value.blocks.working_crs.srid != srid
        ):
            raise ValueError("infrastructure run or metric CRS mismatch")
        if context.mode is RunMode.FROM_SCRATCH and (
            snapshot.facilities or value.fixed_facilities or value.fixed_building_footprints
        ):
            raise ValueError("FROM_SCRATCH cannot consume fixed urban facilities or buildings")
        # A verified source version may legitimately contain no features
        # intersecting the project boundary. The persisted reader verifies
        # the exact selected version set before returning even an empty tuple.
        if value.fixed_building_footprints and not snapshot.buildings:
            raise ValueError("resolved fixed building footprints require snapshot refs")
        count = sum(map(len, (
            value.blocks.blocks, value.parcels, value.buildings,
            value.fixed_facilities, value.fixed_building_footprints,
            value.reserved_school_sites, value.site_obstacles,
        )))
        if count > config.max_spatial_inputs:
            raise ValueError("infrastructure spatial input limit exceeded")
        if any(
            not isinstance(geom, BaseGeometry) or geom.is_empty or not geom.is_valid
            for geom in (*value.fixed_building_footprints, *value.site_obstacles)
        ):
            raise ValueError("invalid fixed building footprint")
        types = tuple(sorted(config.infrastructure_types, key=lambda item: item.code))
        if value.reserved_school_sites and (
            not config.design_school_buildings
            or not any(item.code == "school.general" for item in types)
        ):
            raise ValueError("school reservations require school layout configuration")
        if any(
            not isinstance(item, InfrastructureCandidateGeometry)
            or item.infrastructure_type_code != "school.general"
            or item.site_geometry is None or item.school_building is None
            or item.working_srid != srid for item in value.reserved_school_sites
        ):
            raise ValueError("invalid school reservation geometry")
        reserved = {item.candidate_id: item for item in value.reserved_school_sites}
        if len(reserved) != len(value.reserved_school_sites):
            raise ValueError("duplicate school reservation")
        existing = ExistingInfrastructureAdapter().adapt(
            snapshot, records=value.fixed_facilities, infrastructure_types=types,
            mapping_rules=config.mapping_rules, skip_unmapped=config.skip_unmapped,
        )
        calculator = UnmetDemandCalculator()
        gross = calculator.calculate(
            value.demand_profile, infrastructure_types=types, existing=existing,
        )
        blocks = {item.cleaned_block.block_id: item.cleaned_block.geometry
                  for item in value.blocks.blocks}
        if any(item.block_id not in blocks for item in gross.demands):
            raise ValueError("infrastructure demand references missing block geometry")
        if any(item.working_srid != srid for item in value.buildings):
            raise ValueError("infrastructure building CRS mismatch")
        host_geometries = {item.building_id: item.geometry for item in value.buildings}
        if len(host_geometries) != len(value.buildings):
            raise ValueError("duplicate infrastructure host building identity")
        static_occupied = STRtree([
            *(item.geometry for item in value.buildings),
            *value.fixed_building_footprints,
            *(item.geometry for item in value.fixed_facilities),
            *value.site_obstacles,
        ])
        accepted_geometries: list[BaseGeometry] = []
        served: list[InfrastructureServedDemand] = []
        partials: list[tuple[
            InfrastructureType, InfrastructureCandidateGeometryResult,
            InfrastructureNetworkSnapBatchResult, InfrastructureAccessibilityBatchResult,
            InfrastructureAccessibilityBatchResult,
        ]] = []
        budget_diagnostics: list[StageDiagnostic] = []
        for infra_type in types:
            demands = tuple(
                item for item in gross.demands if item.infrastructure_type_code == infra_type.code
            )
            sites = InfrastructureCandidateSiteGenerator(
                working_srid=srid, max_candidates=config.candidate_policy.max_candidates,
                max_inputs=config.max_spatial_inputs,
            ).generate(
                infra_type, zoned_blocks=value.blocks, parcels=value.parcels,
                buildings=value.buildings,
            )
            selected = _budgeted_sites(sites, len(demands), config.candidate_policy)
            if reserved and infra_type.code == "school.general":
                matching = tuple(item for item in sites.candidates if item.candidate_id in reserved)
                if len(matching) != len(reserved):
                    raise ValueError("reserved school source is no longer available")
                # Keep reservations in the bounded shortlist, then fill the
                # remaining budget with the ordinary spatially sampled sites.
                limit = len(selected.candidates)
                combined = (*matching, *(item for item in selected.candidates
                                          if item.candidate_id not in reserved))
                shortlist = tuple(sorted(combined[:limit], key=lambda item: item.candidate_id))
                selected = replace(selected, candidates=shortlist, diagnostics=replace(
                    selected.diagnostics, candidate_count=len(shortlist),
                ))
            if len(selected.candidates) < len(sites.candidates):
                budget_diagnostics.append(StageDiagnostic(
                    code="infrastructure.candidate_budget",
                    message=(
                        f"{infra_type.code}: spatially selected {len(selected.candidates)} "
                        f"of {len(sites.candidates)} candidates for {len(demands)} demand rows; "
                        "bounded search may leave unmet demand"
                    ),
                    level=StageDiagnosticLevel.WARNING,
                ))
            geometry = InfrastructureCandidateGeometryBuilder().build(
                selected, infrastructure_type=infra_type, occupied=static_occupied,
                design_school_buildings=config.design_school_buildings,
                school_campus_layout=config.school_campus_layout,
            )
            if reserved and infra_type.code == "school.general":
                candidates = {item.candidate_id: item for item in geometry.candidates}
                for site in selected.candidates:
                    if site.candidate_id in reserved:
                        candidates[site.candidate_id] = reserved[site.candidate_id]
                ordered = tuple(candidates[key] for key in sorted(candidates))
                host_count = sum(item.host_building_id is not None for item in ordered)
                full_count = sum(
                    item.site_area_m2 is not None and math.isclose(
                        item.site_area_m2, site.available_area_m2, rel_tol=1e-9, abs_tol=1e-6,
                    )
                    for site in selected.candidates
                    if (item := candidates.get(site.candidate_id)) is not None
                )
                geometry = InfrastructureCandidateGeometryResult(
                    infra_type.code, srid, ordered,
                    InfrastructureCandidateGeometryDiagnostics(
                        candidate_count=len(ordered), polygon_site_count=len(ordered) - host_count,
                        host_building_count=host_count,
                        clipped_site_count=len(ordered) - host_count - full_count,
                        full_source_site_count=full_count,
                    ),
                )
            if config.design_school_buildings and infra_type.code == "school.general":
                budget_diagnostics.append(StageDiagnostic(
                    code="infrastructure.school_layout",
                    message=(
                        f"School sites with feasible conceptual footprints: "
                        f"{sum(item.school_building is not None for item in geometry.candidates)}"
                        f"/{len(selected.candidates)} sampled candidates"
                    ),
                    level=StageDiagnosticLevel.INFO,
                ))
            facilities = tuple(
                item for item in existing.facilities
                if item.infrastructure_type_code == infra_type.code
            )
            snap_inputs: list[InfrastructureNetworkSnapInput] = [
                InfrastructureDemandSnapInput(
                    ref=InfrastructureDemandRef.from_demand(item),
                    point=_point(blocks[item.block_id]), working_srid=srid,
                ) for item in demands
            ]
            snap_inputs.extend(
                ExistingInfrastructureFacilitySnapInput(
                    ref=ExistingInfrastructureFacilityRef.from_facility(item),
                    point=_point(item.geometry), working_srid=srid,
                ) for item in facilities
            )
            snap_inputs.extend(
                InfrastructureCandidateSnapInput(
                    ref=InfrastructureCandidateRef.from_candidate(item),
                    point=_point(item.anchor), working_srid=srid,
                ) for item in geometry.candidates
            )
            snaps = snap_infrastructure_network_batch(
                value.network, tuple(snap_inputs), policy=config.snap_policy,
            )
            existing_access = compute_existing_facility_accessibility_batch(
                value.network, snaps, infrastructure_type=infra_type,
            )
            candidate_access = compute_candidate_site_accessibility_batch(
                value.network, snaps, infrastructure_type=infra_type,
                policy=config.candidate_policy,
            )
            gross_by_key = {item.key: item.gross_demand for item in demands}
            capacity = {item.facility_id: item.capacity for item in facilities}
            # Existing T07 provides one nearest reachable facility per demand.
            # Allocate its finite capacity in stable demand-key order, not once per block.
            for outcome in sorted(existing_access.reachable, key=lambda row: row.demand_ref.key):
                ref = outcome.facility_site_ref
                if not isinstance(ref, ExistingInfrastructureFacilityRef):
                    raise ValueError("invalid existing facility accessibility reference")
                amount = min(gross_by_key[outcome.demand_ref.key], capacity[ref.facility_id])
                capacity[ref.facility_id] -= amount
                if amount > 0:
                    served.append(InfrastructureServedDemand(
                        block_id=outcome.demand_ref.block_id,
                        infrastructure_type_code=infra_type.code, value=amount,
                    ))
            partials.append((infra_type, geometry, snaps, existing_access, candidate_access))

        demand = calculator.calculate(
            value.demand_profile, infrastructure_types=types, existing=existing,
            served=tuple(served),
        )
        results: list[InfrastructureTypeStageOutput] = []
        placement_diagnostics: list[StageDiagnostic] = []
        for infra_type, geometry, snaps, existing_access, candidate_access in partials:
            state = initialize_infrastructure_greedy_placement_state(
                tuple(item for item in demand.demands
                      if item.infrastructure_type_code == infra_type.code),
                tuple(InfrastructureCandidateRef.from_candidate(item)
                      for item in geometry.candidates),
                candidate_accessibility=candidate_access,
            )
            by_key = {
                InfrastructureCandidateRef.from_candidate(item).key: item
                for item in geometry.candidates
            }
            stop = InfrastructurePlacementSelectionStatus.ITERATION_LIMIT_REACHED
            for iteration in range(config.placement_policy.max_iterations):
                benefits = calculate_infrastructure_candidate_benefits(
                    state, infrastructure_type=infra_type,
                )
                dynamic_occupied = STRtree(accepted_geometries)
                feasibility = tuple(
                    _feasibility(
                        by_key[item.candidate_ref.key], infra_type=infra_type,
                        capacity=item.capacity, host_geometries=host_geometries,
                        static_occupied=static_occupied, dynamic_occupied=dynamic_occupied,
                    ) for item in benefits
                )
                selection = select_infrastructure_greedy_candidate(
                    state, benefits, iteration_index=iteration,
                    feasibility_results=feasibility, policy=config.placement_policy,
                )
                if selection.status is not InfrastructurePlacementSelectionStatus.SELECTED:
                    stop = selection.status
                    break
                if selection.selected is None:
                    raise ValueError("selected infrastructure has no candidate")
                candidate = by_key[selection.selected.candidate_ref.key]
                occupied = _occupied_geometry(candidate, host_geometries)
                if occupied is None:
                    raise ValueError("accepted infrastructure lacks geometry")
                accepted_geometries.append(occupied)
                state = apply_infrastructure_greedy_selection(
                    state, selection, infrastructure_type=infra_type,
                )
            residual_demand = math.fsum(item.remaining_demand for item in state.remaining_demand)
            if reserved and infra_type.code == "school.general":
                reserved_used = sum(accepted.candidate_ref.candidate_id in reserved
                                    for accepted in state.accepted_facilities)
                placement_diagnostics.append(StageDiagnostic(
                    code="infrastructure.school_reservations",
                    message=(f"Reserved school sites used: {reserved_used}"
                             f"/{len(reserved)}; remaining demand={residual_demand:.6g}"),
                    level=(StageDiagnosticLevel.WARNING if residual_demand > 1e-9
                           else StageDiagnosticLevel.INFO),
                ))
            reachable_keys = {item.demand_ref.key for item in candidate_access.reachable}
            unreachable_residual = math.fsum(
                item.remaining_demand for item in state.remaining_demand
                if item.key not in reachable_keys
            )
            unavailable_reasons = Counter(
                item.reason.value for item in candidate_access.unavailable
            )
            if residual_demand > 1e-9:
                placement_diagnostics.append(StageDiagnostic(
                    code="infrastructure.residual_accessibility",
                    message=(
                        f"{infra_type.code}: residual demand without any reachable "
                        f"candidate={unreachable_residual:.6g}/{residual_demand:.6g}; "
                        f"unavailable pairs={dict(sorted(unavailable_reasons.items()))}"
                    ),
                    level=StageDiagnosticLevel.WARNING,
                ))
            rejected = Counter(
                reason.value for item in feasibility for reason in item.rejection_reasons
            )
            placement_diagnostics.append(StageDiagnostic(
                code="infrastructure.type_placement",
                message=(
                    f"{infra_type.code}: candidates={len(geometry.candidates)}, "
                    f"placed={len(state.accepted_facilities)}, "
                    f"remaining_demand={residual_demand:.6g}, "
                    f"stop={stop.value}; last evaluated feasible="
                    f"{sum(item.is_feasible for item in feasibility)}/{len(feasibility)}, "
                    f"rejections={dict(sorted(rejected.items()))}"
                ),
                level=(
                    StageDiagnosticLevel.WARNING if residual_demand > 1e-9
                    else StageDiagnosticLevel.INFO
                ),
            ))
            results.append(InfrastructureTypeStageOutput(
                infra_type, geometry, snaps, existing_access, candidate_access, state,
            ))
        output = InfrastructureStageOutput(
            existing=existing, demand=demand, types=tuple(results),
            metrics=InfrastructureMetricsBuilder().build(
                demand, infrastructure_types=types,
                placements=tuple(item.placement for item in results),
                existing_accessibility=tuple(item.existing_accessibility for item in results),
            ),
        )
        fingerprint = StageFingerprintWriter()
        for part in (
            self.name, self.version, str(snapshot.snapshot_id), str(context.seed),
            repr(config), value.network.snapshot.snapshot_id,
        ):
            fingerprint.add_text(part)
        for facility in output.existing.facilities:
            fingerprint.add_text(facility.facility_id)
            fingerprint.add_text(repr(facility.capacity))
            fingerprint.add_bytes(facility.geometry.wkb)
        for demand_item in demand.demands:
            fingerprint.add_text(repr(demand_item))
        for type_result in results:
            for candidate in type_result.candidate_geometry.candidates:
                fingerprint.add_text(candidate.candidate_id)
                fingerprint.add_bytes(candidate.anchor.wkb)
                if candidate.site_geometry is not None:
                    fingerprint.add_bytes(candidate.site_geometry.wkb)
                if candidate.school_building is not None:
                    fingerprint.add_bytes(candidate.school_building.wkb)
                fingerprint.add_text(candidate.host_building_id or "")
            for snapped in type_result.snaps.snapped:
                fingerprint.add_text(repr(snapped))
            for unsnapped in type_result.snaps.unsnapped:
                fingerprint.add_text(repr(unsnapped))
            for access in (type_result.existing_accessibility, type_result.candidate_accessibility):
                for reachable in access.reachable:
                    fingerprint.add_text(repr(reachable))
                for unavailable in access.unavailable:
                    fingerprint.add_text(repr(unavailable))
            for accepted in type_result.placement.accepted_facilities:
                fingerprint.add_text(repr(accepted))
            for remaining in type_result.placement.remaining_demand:
                fingerprint.add_text(repr(remaining))
        for metric in output.metrics.raw_metrics:
            fingerprint.add_text(repr(metric))
        return StageResult(
            output=output, fingerprint=fingerprint.finalize(),
            diagnostics=(*budget_diagnostics, *placement_diagnostics, StageDiagnostic(
                code="infrastructure.completed",
                message=f"Placed {len(accepted_geometries)} infrastructure facilities",
            ),),
        )


def _budgeted_sites(
    sites: InfrastructureCandidateSiteResult,
    demand_count: int,
    policy: InfrastructureCandidateAccessibilityPolicy,
) -> InfrastructureCandidateSiteResult:
    """Bound dense matrix work, retaining all demand rows and distributed sites.

    Small cases retain the original exhaustive search. On overflow, reduce
    candidates before geometry and routing, not the demand or validity rules.
    """
    if demand_count > policy.max_demands:
        raise ConfigError(
            f"Infrastructure demand rows {demand_count} exceed limit {policy.max_demands}; "
            "use a coarser planning grid or a smaller territory."
        )
    if not demand_count or not sites.candidates:
        return sites
    batches = (demand_count + policy.demand_batch_size - 1) // policy.demand_batch_size
    hard_count = min(
        policy.max_candidates,
        policy.max_results // demand_count,
        policy.max_routing_calls // batches,
    )
    if len(sites.candidates) <= hard_count:
        return sites
    if hard_count < 1:
        raise ConfigError(
            "Infrastructure routing budget cannot evaluate even one candidate; "
            "use a coarser planning grid or a smaller territory."
        )
    # Use a tighter work budget after overflow to avoid allocating a million
    # Python outcome objects. Never drop a positive demand row.
    limit = min(hard_count, max(1, 250_000 // demand_count))
    selected = tuple(sorted(
        _spatial_sample(sites.candidates, limit), key=lambda item: item.candidate_id,
    ))
    return replace(
        sites, candidates=selected,
        diagnostics=replace(sites.diagnostics, candidate_count=len(selected)),
    )


def _spatial_sample(
    candidates: tuple[InfrastructureSiteCandidate, ...], limit: int,
) -> tuple[InfrastructureSiteCandidate, ...]:
    """Deterministic balanced median partition, O(n log(limit)) sorting work.

    Each recursive quota owns a separate spatial partition; IDs break ties.
    This is an approximate shortlist, not an optimal facility location solver.
    """
    if limit >= len(candidates):
        return candidates
    if limit == 1:
        mean_x = sum(item.anchor.x for item in candidates) / len(candidates)
        mean_y = sum(item.anchor.y for item in candidates) / len(candidates)
        return (min(candidates, key=lambda item: (
            (item.anchor.x - mean_x) ** 2 + (item.anchor.y - mean_y) ** 2,
            item.candidate_id,
        )),)
    span_x = max(item.anchor.x for item in candidates) - min(
        item.anchor.x for item in candidates
    )
    span_y = max(item.anchor.y for item in candidates) - min(
        item.anchor.y for item in candidates
    )
    ordered = tuple(sorted(candidates, key=lambda item: (
        item.anchor.x if span_x >= span_y else item.anchor.y,
        item.anchor.y if span_x >= span_y else item.anchor.x,
        item.candidate_id,
    )))
    left_limit = limit // 2
    split = len(ordered) * left_limit // limit
    return (
        *_spatial_sample(ordered[:split], left_limit),
        *_spatial_sample(ordered[split:], limit - left_limit),
    )


def _occupied_geometry(
    candidate: InfrastructureCandidateGeometry, hosts: dict[str, BaseGeometry],
) -> BaseGeometry | None:
    if candidate.site_geometry is not None:
        return candidate.site_geometry
    return hosts.get(candidate.host_building_id or "")


def _feasibility(
    candidate: InfrastructureCandidateGeometry, *, infra_type: InfrastructureType,
    capacity: float, host_geometries: dict[str, BaseGeometry],
    static_occupied: STRtree, dynamic_occupied: STRtree,
) -> InfrastructureFeasibilityResult:
    host = host_geometries.get(candidate.host_building_id or "")
    result = validate_infrastructure_candidate_feasibility(
        candidate, infrastructure_type=infra_type, proposed_capacity=capacity,
        host_building_geometry=host,
        host_building_working_srid=candidate.working_srid if host is not None else None,
    )
    geometry = _occupied_geometry(candidate, host_geometries)
    if geometry is None:
        return result
    occupied = len(dynamic_occupied.query(geometry, predicate="intersects")) > 0
    if candidate.site_geometry is not None:
        occupied = occupied or len(static_occupied.query(geometry, predicate="intersects")) > 0
    if occupied:
        return replace(
            result, is_feasible=False,
            rejection_reasons=(
                *result.rejection_reasons,
                InfrastructureFeasibilityRejectionReason.OCCUPIED_LOCATION,
            ),
        )
    return result
