from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import dataclass, replace
from typing import Literal

from shapely.affinity import rotate
from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

from core.urban_generator.blocks import PlanningParcel
from core.urban_generator.buildings import (
    BarFootprintAxis,
    BarFootprintAxisSource,
    BarFootprintSpec,
    BarFrontageFootprintStrategy,
    BuildableEnvelopeBuilder,
    BuildingArchetype,
    BuildingArchetypeConfig,
    BuildingAreaBaseline,
    BuildingAreaCalculationResult,
    BuildingAreaMetricsCalculator,
    BuildingAreaSubject,
    BuildingAttributeAssigner,
    BuildingAttributeAssignmentResult,
    BuildingAttributeConfig,
    BuildingAttributeSubject,
    BuildingConfig,
    BuildingDevelopableMask,
    BuildingEnvelopePolicy,
    BuildingEnvelopeResult,
    BuildingEnvelopeSource,
    BuildingEnvelopeSourceKind,
    BuildingEnvelopeStatus,
    BuildingFootprintStrategy,
    BuildingOrientationAxis,
    BuildingOrientationPolicy,
    BuildingOrientationResult,
    BuildingOrientationSource,
    BuildingOrientationStrategy,
    BuildingPlacementBaseline,
    BuildingPlacementCandidate,
    BuildingPlacementCandidateGenerator,
    BuildingPlacementCandidatePolicy,
    BuildingPlacementConvergenceResult,
    BuildingPlacementConverger,
    BuildingPlacementFrontage,
    BuildingPlacementProposal,
    BuildingPlacementScope,
    BuildingPlacementTargets,
    BuildingSpacingPolicy,
    EngineBuildingEnvelopeConstraintEvaluator,
    PerimeterCourtyardFootprintSpec,
    PerimeterCourtyardFootprintStrategy,
    PlacedBuildingFootprint,
    RectangularPointFootprintSpec,
    RectangularPointFootprintStrategy,
)
from core.urban_generator.buildings.orientation import block_cross_axis, block_layout_axis
from core.urban_generator.buildings.placement import frontages_on_envelope
from core.urban_generator.domain import (
    RunContext,
    RunMode,
    SnapshotLayerRef,
    StageDiagnostic,
    StageDiagnosticLevel,
    StageFingerprint,
    StageResult,
    TerritorySnapshot,
    build_stage_fingerprint,
    require_stage_input,
)
from core.urban_generator.infrastructure import InfrastructureCandidateGeometry
from core.urban_generator.stages.blocks import BlocksAndParcelsStageOutput
from core.urban_generator.stages.catalog import (
    BLOCKS_AND_PARCELS_STAGE,
    BUILDINGS_STAGE,
)
from core.urban_generator.zoning import ZoneClass


@dataclass(frozen=True, slots=True)
class BuildingZoneTarget:
    zone_class: ZoneClass
    target_coverage_ratio: float
    target_far: float
    coverage_tolerance: float = 0.02
    far_tolerance: float = 0.10

    def __post_init__(self) -> None:
        if not isinstance(self.zone_class, ZoneClass):
            raise TypeError("zone_class must be ZoneClass")
        for name in (
            "target_coverage_ratio",
            "target_far",
            "coverage_tolerance",
            "far_tolerance",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) < 0.0
            ):
                raise ValueError(f"{name} must be finite and non-negative")
        if self.target_coverage_ratio > 1.0:
            raise ValueError("target_coverage_ratio must be <= 1")
        if self.coverage_tolerance > 1.0:
            raise ValueError("coverage_tolerance must be <= 1")

    def targets(self, *, site_area_m2: float) -> BuildingPlacementTargets:
        return BuildingPlacementTargets(
            site_area_m2=site_area_m2,
            target_coverage_ratio=float(self.target_coverage_ratio),
            target_far=float(self.target_far),
            coverage_tolerance=float(self.coverage_tolerance),
            far_tolerance=float(self.far_tolerance),
        )


FootprintSpec = (
    RectangularPointFootprintSpec
    | BarFootprintSpec
    | PerimeterCourtyardFootprintSpec
)


@dataclass(frozen=True, slots=True)
class BuildingArchetypeStageSpec:
    archetype: BuildingArchetype
    footprint_spec: FootprintSpec
    planning_floor_area_multiplier: float = 1.0
    priority: float = 0.0
    alternative_footprint_specs: tuple[FootprintSpec, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.archetype, BuildingArchetype):
            raise TypeError("archetype must be BuildingArchetype")
        if not isinstance(
            self.footprint_spec,
            (
                RectangularPointFootprintSpec,
                BarFootprintSpec,
                PerimeterCourtyardFootprintSpec,
            ),
        ):
            raise TypeError("unsupported building footprint spec")
        if not isinstance(self.alternative_footprint_specs, tuple) or any(
            type(spec) is not type(self.footprint_spec) for spec in self.alternative_footprint_specs
        ) or len(self.alternative_footprint_specs) > 3:
            raise ValueError("expected at most three alternative specs of the same strategy")
        multiplier = self.planning_floor_area_multiplier
        if (
            isinstance(multiplier, bool)
            or not isinstance(multiplier, (int, float))
            or not math.isfinite(float(multiplier))
            or float(multiplier) <= 0.0
        ):
            raise ValueError(
                "planning_floor_area_multiplier must be positive and finite"
            )
        priority = self.priority
        if (
            isinstance(priority, bool)
            or not isinstance(priority, (int, float))
            or not math.isfinite(float(priority))
        ):
            raise ValueError("priority must be finite")


@dataclass(frozen=True, slots=True)
class BuildingSourceBaseline:
    source_id: str
    placement: BuildingPlacementBaseline = BuildingPlacementBaseline()
    area: BuildingAreaBaseline = BuildingAreaBaseline()

    def __post_init__(self) -> None:
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise ValueError("source_id must be a non-empty string")
        if not isinstance(self.placement, BuildingPlacementBaseline):
            raise TypeError("placement must be BuildingPlacementBaseline")
        if not isinstance(self.area, BuildingAreaBaseline):
            raise TypeError("area must be BuildingAreaBaseline")


@dataclass(frozen=True, slots=True)
class BuildingStageInput:
    blocks: BlocksAndParcelsStageOutput
    existing_footprints: tuple[PlacedBuildingFootprint, ...] = ()
    source_baselines: tuple[BuildingSourceBaseline, ...] = ()
    reserved_school_sites: tuple[InfrastructureCandidateGeometry, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.blocks, BlocksAndParcelsStageOutput):
            raise TypeError("blocks must be BlocksAndParcelsStageOutput")
        if not isinstance(self.existing_footprints, tuple):
            raise TypeError("existing_footprints must be an immutable tuple")
        if any(
            not isinstance(item, PlacedBuildingFootprint)
            for item in self.existing_footprints
        ):
            raise TypeError(
                "existing_footprints must contain PlacedBuildingFootprint values"
            )
        if not isinstance(self.source_baselines, tuple):
            raise TypeError("source_baselines must be an immutable tuple")
        if any(
            not isinstance(item, BuildingSourceBaseline)
            for item in self.source_baselines
        ):
            raise TypeError(
                "source_baselines must contain BuildingSourceBaseline values"
            )
        if not isinstance(self.reserved_school_sites, tuple) or any(
            not isinstance(item, InfrastructureCandidateGeometry)
            or item.infrastructure_type_code != "school.general"
            or item.site_geometry is None or item.school_building is None
            for item in self.reserved_school_sites
        ):
            raise ValueError("invalid reserved school sites")
        ids = tuple(item.candidate_id for item in self.reserved_school_sites)
        if ids != tuple(sorted(set(ids))):
            raise ValueError("reserved school sites must be sorted and unique")
        source_ids = tuple(item.source_id for item in self.source_baselines)
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("source baseline ids must be unique")


@dataclass(frozen=True, slots=True)
class BuildingStageConfig:
    building: BuildingConfig
    attributes: BuildingAttributeConfig
    archetype_specs: tuple[BuildingArchetypeStageSpec, ...]
    zone_targets: tuple[BuildingZoneTarget, ...]
    envelope_policy: BuildingEnvelopePolicy = BuildingEnvelopePolicy()
    candidate_policy: BuildingPlacementCandidatePolicy = (
        BuildingPlacementCandidatePolicy()
    )
    orientation_policy: BuildingOrientationPolicy = BuildingOrientationPolicy()
    spacing_policy: BuildingSpacingPolicy = BuildingSpacingPolicy()
    max_sources: int = 100_000
    max_grid_scan_cells: int = 1_000_000
    max_frontage_samples: int = 1_000_000
    max_candidates_per_source: int = 50_000
    max_iterations_per_source: int = 50_000
    max_spacing_footprints: int = 100_000
    max_spacing_candidates: int = 20_000
    adaptive_archetype_selection: bool = False
    compare_block_layouts: bool = False
    reserve_school_sites: bool = False
    coherent_block_grid: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.coherent_block_grid, bool):
            raise TypeError("coherent_block_grid must be bool")
        if not isinstance(self.reserve_school_sites, bool):
            raise TypeError("reserve_school_sites must be bool")
        if not isinstance(self.compare_block_layouts, bool):
            raise TypeError("compare_block_layouts must be bool")
        if self.compare_block_layouts and not self.adaptive_archetype_selection:
            raise ValueError("block layout comparison requires adaptive archetype selection")
        if not isinstance(self.adaptive_archetype_selection, bool):
            raise TypeError("adaptive_archetype_selection must be bool")
        if not isinstance(self.building, BuildingConfig):
            raise TypeError("building must be BuildingConfig")
        if not isinstance(self.attributes, BuildingAttributeConfig):
            raise TypeError("attributes must be BuildingAttributeConfig")
        if not isinstance(self.archetype_specs, tuple):
            raise TypeError("archetype_specs must be an immutable tuple")
        if any(
            not isinstance(item, BuildingArchetypeStageSpec)
            for item in self.archetype_specs
        ):
            raise TypeError(
                "archetype_specs must contain BuildingArchetypeStageSpec values"
            )
        archetypes = tuple(item.archetype for item in self.archetype_specs)
        if len(archetypes) != len(set(archetypes)):
            raise ValueError("archetype_specs must be unique by archetype")
        if set(archetypes) != {
            profile.archetype for profile in self.building.archetypes
        }:
            raise ValueError(
                "archetype_specs must cover exactly the configured archetypes"
            )
        if not isinstance(self.zone_targets, tuple):
            raise TypeError("zone_targets must be an immutable tuple")
        if any(
            not isinstance(item, BuildingZoneTarget)
            for item in self.zone_targets
        ):
            raise TypeError(
                "zone_targets must contain BuildingZoneTarget values"
            )
        zones = tuple(item.zone_class for item in self.zone_targets)
        if len(zones) != len(set(zones)):
            raise ValueError("zone_targets must be unique by zone_class")
        for name in (
            "max_sources",
            "max_grid_scan_cells",
            "max_frontage_samples",
            "max_candidates_per_source",
            "max_iterations_per_source",
            "max_spacing_footprints",
            "max_spacing_candidates",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True, slots=True)
class BuildingSourceStageResult:
    source_id: str
    source_kind: BuildingEnvelopeSourceKind
    zone_class: ZoneClass
    archetype: BuildingArchetype | None
    envelope: BuildingEnvelopeResult
    candidate_count: int
    proposal_count: int
    placement: BuildingPlacementConvergenceResult | None
    coherent_grid: bool = False
    cross_grid: bool = False
    wing_form: Literal["l", "u"] | None = None


@dataclass(frozen=True, slots=True)
class BuildingStageOwnershipRef:
    building_id: str
    source_id: str
    block_id: str
    zone_id: str
    zone_class: ZoneClass


@dataclass(frozen=True, slots=True)
class BuildingStageBlockRef:
    block_id: str
    zone_id: str
    zone_class: ZoneClass
    area_m2: float


@dataclass(frozen=True, slots=True)
class BuildingStageOutput:
    sources: tuple[BuildingSourceStageResult, ...]
    accepted_proposals: tuple[BuildingPlacementProposal, ...]
    ownership: tuple[BuildingStageOwnershipRef, ...]
    blocks: tuple[BuildingStageBlockRef, ...]
    attributes: BuildingAttributeAssignmentResult
    area_subjects: tuple[BuildingAreaSubject, ...]
    area_metrics: BuildingAreaCalculationResult
    fixed_building_refs: tuple[SnapshotLayerRef, ...]
    reserved_school_sites: tuple[InfrastructureCandidateGeometry, ...] = ()


@dataclass(frozen=True, slots=True)
class _ResolvedBuildingSource:
    source: BuildingEnvelopeSource
    mask: BuildingDevelopableMask
    block_id: str
    zone_id: str
    zone_class: ZoneClass
    frontages: tuple[BuildingPlacementFrontage, ...]

    @property
    def site_area_m2(self) -> float:
        return float(self.source.geometry.area)


class BuildingStage:
    """Compose S08 capabilities from S07 block/parcel output."""

    name = BUILDINGS_STAGE
    version = "1.0.0"
    dependencies = (BLOCKS_AND_PARCELS_STAGE,)

    def __init__(
        self,
        *,
        constraint_evaluators: tuple[
            EngineBuildingEnvelopeConstraintEvaluator, ...
        ] = (),
    ) -> None:
        if not isinstance(constraint_evaluators, tuple):
            raise TypeError(
                "constraint_evaluators must be an immutable tuple"
            )
        if any(
            not isinstance(item, EngineBuildingEnvelopeConstraintEvaluator)
            for item in constraint_evaluators
        ):
            raise TypeError(
                "constraint_evaluators must contain "
                "EngineBuildingEnvelopeConstraintEvaluator values"
            )
        self._constraint_evaluators = tuple(
            sorted(
                constraint_evaluators,
                key=lambda item: item.evaluation_id,
            )
        )

    def validate_input(self, value: object) -> BuildingStageInput:
        return require_stage_input(
            value,
            BuildingStageInput,
            stage_name=self.name,
        )

    def execute(
        self,
        *,
        snapshot: TerritorySnapshot,
        context: RunContext,
        stage_input: BuildingStageInput,
        config: BuildingStageConfig,
    ) -> StageResult[BuildingStageOutput]:
        value = self.validate_input(stage_input)
        if not isinstance(config, BuildingStageConfig):
            raise TypeError("buildings config must be BuildingStageConfig")
        self._validate_alignment(
            snapshot=snapshot,
            context=context,
            value=value,
            config=config,
        )

        sources = _resolve_sources(
            value.blocks,
            building_config=config.building,
            working_srid=context.working_srid,
        )
        if len(sources) > config.max_sources:
            raise ValueError(
                f"building source limit exceeded: "
                f"{len(sources)} > {config.max_sources}"
            )

        spec_by_archetype = {
            item.archetype: item for item in config.archetype_specs
        }
        target_by_zone = {
            item.zone_class: item for item in config.zone_targets
        }
        baseline_by_source = {
            item.source_id: item for item in value.source_baselines
        }
        source_ids = {item.source.source_id for item in sources}
        unknown_baselines = set(baseline_by_source) - source_ids
        if unknown_baselines:
            raise ValueError(
                "building source baselines reference unknown sources: "
                + ", ".join(sorted(unknown_baselines))
            )
        envelope_builder = BuildableEnvelopeBuilder(
            working_srid=context.working_srid,
            policy=config.envelope_policy,
        )
        candidate_generator = BuildingPlacementCandidateGenerator(
            working_srid=context.working_srid,
            policy=config.candidate_policy,
            max_grid_scan_cells=config.max_grid_scan_cells,
            max_frontage_samples=config.max_frontage_samples,
            max_candidates=config.max_candidates_per_source,
        )
        orientation_strategy = BuildingOrientationStrategy(
            working_srid=context.working_srid,
            policy=config.orientation_policy,
        )

        source_results: list[BuildingSourceStageResult] = []
        accepted: list[BuildingPlacementProposal] = []
        accepted_meta: dict[
            str,
            tuple[ZoneClass, BuildingArchetype, str, str],
        ] = {}
        spacing_footprints = list(value.existing_footprints)
        reserved_index = STRtree([
            item.site_geometry.buffer(max(0.01, config.spacing_policy.minimum_gap_m))
            for item in value.reserved_school_sites if item.site_geometry is not None
        ])

        shared_axes: dict[str, BuildingOrientationAxis] = {}
        shared_origins: dict[str, tuple[float, float]] = {}
        if (config.coherent_block_grid and config.candidate_policy.include_grid
                and not config.candidate_policy.include_frontage):
            frontages_by_block: dict[str, list[BuildingPlacementFrontage]] = {}
            for resolved in sources:
                frontages_by_block.setdefault(resolved.block_id, []).extend(resolved.frontages)
            for item in value.blocks.association.blocks:
                block_id = item.cleaned_block.block_id
                if block_id in frontages_by_block:
                    geometry = item.cleaned_block.geometry
                    shared_origins[block_id] = (
                        float(geometry.centroid.x), float(geometry.centroid.y),
                    )
                    shared_axes[block_id] = block_layout_axis(
                        geometry, block_id=block_id,
                        working_srid=context.working_srid,
                        frontages=tuple(frontages_by_block[block_id]),
                    )
        attempted_types: Counter[str] = Counter()
        feasible_types: Counter[str] = Counter()

        def place_source(
            resolved: _ResolvedBuildingSource,
            occupied: tuple[PlacedBuildingFootprint, ...],
        ) -> BuildingSourceStageResult:
            target_policy = target_by_zone.get(resolved.zone_class)
            if target_policy is None:
                raise ValueError(
                    "missing building zone target for "
                    f"{resolved.zone_class.value!r}"
                )
            envelope = envelope_builder.build(
                resolved.source,
                developable_mask=resolved.mask,
                snapshot=snapshot,
                context=context,
                constraint_evaluators=self._constraint_evaluators,
            )
            if envelope.status is not BuildingEnvelopeStatus.READY:
                return BuildingSourceStageResult(
                    source_id=resolved.source.source_id,
                    source_kind=resolved.source.source_kind,
                    zone_class=resolved.zone_class,
                    archetype=None,
                    envelope=envelope,
                    candidate_count=0,
                    proposal_count=0,
                    placement=None,
                )

            preferred = _select_archetype(
                source=resolved, config=config.building, context=context,
            )
            profiles: tuple[BuildingArchetypeConfig, ...] = (preferred,)
            if config.adaptive_archetype_selection:
                profiles += tuple(
                    item for item in config.building.eligible_archetypes(resolved.zone_class)
                    if item.archetype != preferred.archetype
                    and _scope_allows(item.placement_scope, resolved.source.source_kind)
                )
            baseline = baseline_by_source.get(
                resolved.source.source_id,
                BuildingSourceBaseline(resolved.source.source_id),
            )
            converger = BuildingPlacementConverger(
                working_srid=context.working_srid,
                spacing_policy=config.spacing_policy,
                max_proposals=max(1, config.max_candidates_per_source),
                max_iterations=config.max_iterations_per_source,
                max_spacing_footprints=config.max_spacing_footprints,
                max_spacing_candidates=config.max_spacing_candidates,
            )
            targets = target_policy.targets(site_area_m2=resolved.site_area_m2)

            def evaluate_trial(
                profile: BuildingArchetypeConfig,
                proposals: tuple[BuildingPlacementProposal, ...],
                candidate_count: int,
                *,
                coherent_grid: bool = False,
                cross_grid: bool = False,
                wing_form: Literal["l", "u"] | None = None,
            ) -> _ArchetypeTrial:
                placement = converger.converge(
                    proposals, targets=targets, baseline=baseline.placement,
                    existing_footprints=occupied,
                )
                attempted_types[profile.archetype.value] += 1
                if placement.accepted:
                    feasible_types[profile.archetype.value] += 1
                return _ArchetypeTrial(
                    profile, candidate_count, len(proposals), placement,
                    coherent_grid=coherent_grid, cross_grid=cross_grid, wing_form=wing_form,
                )

            # The candidate lattice and its orientations depend on the source
            # and layout axis, not on footprint type or dimensions.
            oriented_cache: dict[
                BuildingOrientationAxis | None,
                tuple[tuple[BuildingPlacementCandidate, BuildingOrientationResult], ...],
            ] = {}
            trials: list[_ArchetypeTrial] = []
            for candidate_profile in profiles:
                spec = spec_by_archetype[candidate_profile.archetype]
                variants: tuple[BuildingArchetypeStageSpec, ...] = (spec,)
                if config.adaptive_archetype_selection:
                    variants += tuple(
                        replace(spec, footprint_spec=alternative, alternative_footprint_specs=())
                        for alternative in spec.alternative_footprint_specs
                    )
                # Store feasible proposals separately for each orientation grid.
                # A mixed-size trial can reuse them without generating geometry twice.
                size_groups: dict[
                    int, list[tuple[tuple[BuildingPlacementProposal, ...], int]]
                ] = {}
                axis = shared_axes.get(resolved.block_id)
                axes: tuple[BuildingOrientationAxis | None, ...] = (None,)
                if axis is not None and candidate_profile.footprint_strategy in (
                    BuildingFootprintStrategy.BAR, BuildingFootprintStrategy.RECTANGULAR_POINT,
                ):
                    axes += (axis,)
                    if (
                        config.adaptive_archetype_selection
                        and candidate_profile.footprint_strategy is BuildingFootprintStrategy.BAR
                    ):
                        axes += (block_cross_axis(
                            axis, block_id=resolved.block_id,
                            origin=shared_origins[resolved.block_id],
                        ),)
                for stage_spec in variants:
                    _validate_strategy_spec(
                        strategy=candidate_profile.footprint_strategy,
                        stage_spec=stage_spec,
                        source_kind=resolved.source.source_kind,
                    )
                    variant_trials: list[_ArchetypeTrial] = []
                    for axis_index, layout_axis in enumerate(axes):
                        proposals, candidate_count = _proposals_for_source(
                            resolved=resolved,
                            envelope=envelope,
                            profile_strategy=candidate_profile.footprint_strategy,
                            stage_spec=stage_spec,
                            candidate_generator=candidate_generator,
                            orientation_strategy=orientation_strategy,
                            oriented_cache=oriented_cache,
                            working_srid=context.working_srid,
                            layout_axis=layout_axis,
                            grid_origin=(
                                shared_origins[resolved.block_id]
                                if layout_axis is not None else None
                            ),
                        )
                        if value.reserved_school_sites:
                            proposals = tuple(
                                item for item in proposals
                                if not len(reserved_index.query(
                                    item.geometry, predicate="intersects",
                                ))
                            )
                        if (
                            len(variants) > 1
                            and candidate_profile.footprint_strategy
                            is BuildingFootprintStrategy.BAR
                            and proposals
                        ):
                            size_groups.setdefault(axis_index, []).append(
                                (proposals, candidate_count)
                            )
                        if layout_axis is not None:
                            proposals = _rank_grid_proposals(
                                proposals, axis=layout_axis,
                                origin=shared_origins[resolved.block_id],
                            )
                        variant_trials.append(evaluate_trial(
                            candidate_profile, proposals, candidate_count,
                            coherent_grid=layout_axis is not None, cross_grid=axis_index == 2,
                        ))
                    # Preserve the previous comparison, then consider the
                    # orthogonal layout independently under the same targets.
                    trials.append(_prefer_coherent_trial(variant_trials[:2]))
                    trials.extend(variant_trials[2:])
                # A large bar and a shorter bar may jointly meet the target
                # when neither uniform-size layout can. Keep all prior trials.
                mixed_trials: dict[int, _ArchetypeTrial] = {}
                for axis_index, groups_for_grid in sorted(size_groups.items()):
                    if len(groups_for_grid) < 2:
                        continue
                    count = sum(len(items) for items, _ in groups_for_grid)
                    if (
                        count > converger.max_proposals
                        or len(occupied) + min(count, converger.max_iterations)
                        > converger.max_spacing_footprints
                    ):
                        continue
                    combined = tuple(
                        replace(
                            item,
                            proposal_id=f"{item.proposal_id}:size:{size_index}",
                            # Equal-size rotated bars can differ by floating-point noise.
                            priority=round(item.footprint_area_m2, 6),
                        )
                        for size_index, (items, _) in enumerate(groups_for_grid)
                        for item in items
                    )
                    mixed_axis = axes[axis_index]
                    if mixed_axis is not None:
                        combined = _rank_grid_proposals(
                            combined, axis=mixed_axis,
                            origin=shared_origins[resolved.block_id],
                        )
                    mixed_trials[axis_index] = evaluate_trial(
                        candidate_profile, combined,
                        sum(candidate_count for _, candidate_count in groups_for_grid),
                        coherent_grid=axis_index != 0, cross_grid=axis_index == 2,
                    )
                previous = [mixed_trials[k] for k in (0, 1) if k in mixed_trials]
                if previous:
                    trials.append(_prefer_coherent_trial(previous))
                if 2 in mixed_trials:
                    trials.append(mixed_trials[2])

                # Retain ring trials; offer smaller orthogonal buildings in the
                # current adaptive perimeter profile as independent alternatives.
                if (
                    config.adaptive_archetype_selection
                    and candidate_profile.footprint_strategy is BuildingFootprintStrategy.PERIMETER
                    and isinstance(spec.footprint_spec, PerimeterCourtyardFootprintSpec)
                    and spec.footprint_spec.require_usable_court
                ):
                    center = resolved.source.geometry.centroid
                    origin = (float(center.x), float(center.y))
                    wing_axis = axis or block_layout_axis(
                        resolved.source.geometry, block_id=resolved.block_id,
                        working_srid=context.working_srid, frontages=resolved.frontages,
                    )
                    anchors = candidate_generator.generate(
                        envelope, grid_angle_degrees=wing_axis.angle_degrees,
                        grid_origin=origin,
                    ).candidates
                    wing_strategy = PerimeterCourtyardFootprintStrategy(
                        working_srid=context.working_srid,
                    )
                    forms: tuple[Literal["l", "u"], ...] = ("l", "u")
                    for form in forms:
                        geometries = wing_strategy.create_open_wings(
                            envelope, spec=spec.footprint_spec, form=form,
                            anchors=tuple(item.point for item in anchors),
                            angle_degrees=wing_axis.angle_degrees,
                            target_footprint_area_m2=(
                                target_policy.target_coverage_ratio * resolved.site_area_m2
                            ),
                        )
                        proposals = tuple(
                            _proposal(
                                source_id=resolved.source.source_id,
                                archetype=spec.archetype, index=index,
                                geometry=geometry, working_srid=context.working_srid,
                                stage_spec=spec,
                            )
                            for index, geometry in enumerate(geometries)
                            if not value.reserved_school_sites
                            or not len(reserved_index.query(geometry, predicate="intersects"))
                        )
                        proposals = _rank_grid_proposals(
                            proposals, axis=wing_axis, origin=origin,
                        )
                        trials.append(evaluate_trial(
                            candidate_profile, proposals, len(anchors),
                            coherent_grid=True, wing_form=form,
                        ))
            chosen = _choose_archetype_trial(trials)
            profile = chosen.profile
            candidate_count = chosen.candidate_count
            placement = chosen.placement
            return BuildingSourceStageResult(
                source_id=resolved.source.source_id,
                source_kind=resolved.source.source_kind,
                zone_class=resolved.zone_class,
                archetype=profile.archetype,
                envelope=envelope,
                candidate_count=candidate_count,
                proposal_count=chosen.proposal_count,
                placement=placement,
                coherent_grid=chosen.coherent_grid,
                cross_grid=chosen.cross_grid,
                wing_form=chosen.wing_form,
            )

        # Compare alternative layouts of the same land, never stack them.
        # Preserve legacy ordering and explicit source baseline accounting.
        groups = _layout_groups(
            sources, value.blocks, config.building,
            enabled=config.compare_block_layouts and not value.source_baselines,
        )
        chosen_sources: list[_ResolvedBuildingSource] = []
        compared_blocks = selected_blocks = 0
        for group, whole_block in groups:
            occupied = list(spacing_footprints)
            results: list[BuildingSourceStageResult] = []
            for resolved in group:
                placed = place_source(resolved, tuple(occupied))
                results.append(placed)
                occupied.extend(_placed_footprints(placed, context.working_srid))
            if whole_block is not None:
                compared_blocks += 1
                alternative = place_source(whole_block, tuple(spacing_footprints))
                if _prefer_block_layout(
                    results, alternative,
                    target_by_zone[whole_block.zone_class].targets(
                        site_area_m2=whole_block.site_area_m2,
                    ),
                ):
                    group = (whole_block,)
                    results = [alternative]
                    selected_blocks += 1
            for resolved, placed in zip(group, results, strict=True):
                chosen_sources.append(resolved)
                source_results.append(placed)
                if placed.placement is None or placed.archetype is None:
                    continue
                for proposal in placed.placement.accepted:
                    accepted.append(proposal)
                    accepted_meta[proposal.proposal_id] = (
                        resolved.zone_class, placed.archetype,
                        resolved.block_id, resolved.zone_id,
                    )
                spacing_footprints.extend(_placed_footprints(placed, context.working_srid))

        ordered_accepted = tuple(
            sorted(accepted, key=lambda item: item.proposal_id)
        )
        attribute_subjects = tuple(
            BuildingAttributeSubject(
                building_id=proposal.proposal_id,
                source_id=proposal.source_id,
                zone_class=accepted_meta[proposal.proposal_id][0],
                archetype=accepted_meta[proposal.proposal_id][1],
            )
            for proposal in ordered_accepted
        )
        ownership = tuple(
            BuildingStageOwnershipRef(
                building_id=proposal.proposal_id,
                source_id=proposal.source_id,
                block_id=accepted_meta[proposal.proposal_id][2],
                zone_id=accepted_meta[proposal.proposal_id][3],
                zone_class=accepted_meta[proposal.proposal_id][0],
            )
            for proposal in ordered_accepted
        )
        block_refs = _block_refs(value.blocks)
        attributes = BuildingAttributeAssigner(
            max_subjects=max(1, config.max_sources * config.max_candidates_per_source)
        ).assign(
            attribute_subjects,
            config=config.attributes,
            context=context,
        )
        attributes_by_id = {
            item.building_id: item for item in attributes.buildings
        }
        area_subjects = tuple(
            BuildingAreaSubject(
                building_id=proposal.proposal_id,
                geometry=proposal.geometry,
                attributes=attributes_by_id[proposal.proposal_id],
                working_srid=context.working_srid,
            )
            for proposal in ordered_accepted
        )
        total_site_area = math.fsum(source.site_area_m2 for source in chosen_sources)
        if total_site_area <= 0.0:
            raise ValueError("building stage requires positive total source area")
        total_area_baseline = BuildingAreaBaseline(
            footprint_area_m2=math.fsum(
                item.area.footprint_area_m2
                for item in value.source_baselines
            ),
            gfa_m2=math.fsum(
                item.area.gfa_m2 for item in value.source_baselines
            ),
        )
        area_metrics = BuildingAreaMetricsCalculator(
            working_srid=context.working_srid,
            max_subjects=max(1, config.max_sources * config.max_candidates_per_source),
        ).calculate(
            area_subjects,
            site_area_m2=total_site_area,
            baseline=total_area_baseline,
        )
        output = BuildingStageOutput(
            sources=tuple(source_results),
            accepted_proposals=ordered_accepted,
            ownership=ownership,
            blocks=block_refs,
            attributes=attributes,
            area_subjects=area_subjects,
            area_metrics=area_metrics,
            fixed_building_refs=snapshot.buildings,
            reserved_school_sites=value.reserved_school_sites,
        )
        unmet = sum(
            result.placement is not None
            and not result.placement.diagnostics.targets_met
            for result in source_results
        )
        blocked = sum(
            result.envelope.status is not BuildingEnvelopeStatus.READY
            for result in source_results
        )
        selected_types = Counter(item.attributes.archetype.value for item in area_subjects)
        residential_areas = [
            item.geometry.area for item in area_subjects
            if item.attributes.zone_class in (ZoneClass.RESIDENTIAL, ZoneClass.MIXED)
        ]
        small_count = sum(area <= 144.0 + 1e-6 for area in residential_areas)
        mean_area = math.fsum(residential_areas) / max(1, len(residential_areas))
        return StageResult(
            output=output,
            fingerprint=_fingerprint(
                snapshot=snapshot,
                context=context,
                config=config,
                output=output,
                evaluator_ids=tuple(
                    item.evaluation_id for item in self._constraint_evaluators
                ),
            ),
            diagnostics=(
                StageDiagnostic(
                    code="buildings.completed",
                    message=(
                        f"buildings completed: {len(chosen_sources)} sources, "
                        f"{len(ordered_accepted)} accepted buildings, "
                        f"{unmet} unmet targets, {blocked} blocked envelopes"
                    ),
                    level=(
                        StageDiagnosticLevel.WARNING
                        if unmet or blocked
                        else StageDiagnosticLevel.INFO
                    ),
                ),
                StageDiagnostic(
                    code="buildings.block_layout_comparison",
                    message=f"Whole-block layouts selected: {selected_blocks}/{compared_blocks}",
                    level=StageDiagnosticLevel.INFO,
                ),
                StageDiagnostic(
                    code="buildings.archetype_trials",
                    message=(
                        f"Layout trials by type: {dict(sorted(attempted_types.items()))}; "
                        f"nonempty: {dict(sorted(feasible_types.items()))}; "
                        f"selected buildings: {dict(sorted(selected_types.items()))}"
                    ),
                    level=StageDiagnosticLevel.INFO,
                ),
                StageDiagnostic(
                    code="buildings.open_wing_layouts",
                    message=(
                        "Selected open-wing sources: "
                        f"L={sum(item.wing_form == 'l' for item in source_results)}, "
                        f"U={sum(item.wing_form == 'u' for item in source_results)}"
                    ),
                    level=StageDiagnosticLevel.INFO,
                ),
                StageDiagnostic(
                    code="buildings.residential_morphology",
                    message=(
                        f"Residential/mixed-zone buildings: {len(residential_areas)}; "
                        f"footprints <=144 m2: {small_count}; mean footprint={mean_area:.6g} m2"
                    ),
                    level=StageDiagnosticLevel.INFO,
                ),
                StageDiagnostic(
                    code="buildings.mixed_bar_sizes",
                    message=(
                        "Sources with multiple bar footprint sizes: "
                        f"{sum(_has_mixed_bar_sizes(item) for item in source_results)}"
                    ),
                    level=StageDiagnosticLevel.INFO,
                ),
                StageDiagnostic(
                    code="buildings.cross_grid",
                    message=(
                        "Sources using orthogonal bar layout: "
                        f"{sum(item.cross_grid for item in source_results)}"
                    ),
                    level=StageDiagnosticLevel.INFO,
                ),
                StageDiagnostic(
                    code="buildings.coherent_grid",
                    message=("Shared block orientation and lattice: "
                             f"{sum(item.coherent_grid for item in source_results)} "
                             f"selected sources; {len(shared_axes)} eligible blocks"),
                    level=StageDiagnosticLevel.INFO,
                ),
                StageDiagnostic(
                    code="buildings.school_reservations",
                    message=(f"Reserved school sites before building placement: "
                             f"{len(value.reserved_school_sites)}"),
                    level=StageDiagnosticLevel.INFO,
                ),
            ),
        )

    @staticmethod
    def _validate_alignment(
        *,
        snapshot: TerritorySnapshot,
        context: RunContext,
        value: BuildingStageInput,
        config: BuildingStageConfig,
    ) -> None:
        working_srid = context.working_srid
        if snapshot.settings.working_srid != working_srid:
            raise ValueError("building working_srid must match snapshot")
        if value.blocks.subdivision.working_crs.srid != working_srid:
            raise ValueError(
                "building block/parcel working_srid must match run context"
            )
        if any(
            item.working_srid != working_srid
            for item in value.existing_footprints
        ):
            raise ValueError(
                "existing building footprints must match run working_srid"
            )
        if value.reserved_school_sites and not config.reserve_school_sites:
            raise ValueError("school reservations require the configured reservation policy")
        if any(item.working_srid != working_srid for item in value.reserved_school_sites):
            raise ValueError("school reservations must match run working_srid")
        if context.mode is RunMode.FROM_SCRATCH:
            if snapshot.buildings:
                raise ValueError(
                    "FROM_SCRATCH building stage must not consume fixed building refs"
                )
            if value.existing_footprints or value.source_baselines:
                raise ValueError(
                    "FROM_SCRATCH building stage must not consume fixed building state"
                )
        elif snapshot.buildings and not value.existing_footprints:
            raise ValueError(
                "EXPANSION snapshot building refs require resolved existing footprints"
            )
        for profile in config.building.archetypes:
            for zone_class in profile.allowed_zones:
                config.attributes.rule(zone_class, profile.archetype)


@dataclass(frozen=True, slots=True)
class _ArchetypeTrial:
    profile: BuildingArchetypeConfig
    candidate_count: int
    proposal_count: int
    placement: BuildingPlacementConvergenceResult
    coherent_grid: bool = False
    cross_grid: bool = False
    wing_form: Literal["l", "u"] | None = None

    @property
    def floor_area(self) -> float:
        return math.fsum(item.planning_floor_area_m2 for item in self.placement.accepted)

    @property
    def mean_footprint(self) -> float:
        accepted = self.placement.accepted
        return math.fsum(item.footprint_area_m2 for item in accepted) / max(1, len(accepted))


def _rank_grid_proposals(
    proposals: tuple[BuildingPlacementProposal, ...],
    *,
    axis: BuildingOrientationAxis,
    origin: tuple[float, float],
) -> tuple[BuildingPlacementProposal, ...]:
    """Resolve equal placement priorities by rows in the shared block frame.

    Keep the primary priority (e.g. larger bars first). Within each priority,
    exhaust a row along the building axis before starting the next row. Use
    quantized local coordinates to avoid floating-point noise after rotation.
    The converger still enforces spacing and both density bounds.
    """
    angle = math.radians(axis.angle_degrees)
    cosine, sine = math.cos(angle), math.sin(angle)

    def key(item: BuildingPlacementProposal) -> tuple[float, float, float, str]:
        center = item.geometry.centroid
        dx, dy = center.x - origin[0], center.y - origin[1]
        row = round(-dx * sine + dy * cosine, 6)
        column = round(dx * cosine + dy * sine, 6)
        return (-item.priority, row, column, item.proposal_id)

    ordered = sorted(proposals, key=key)
    return tuple(
        replace(item, priority=float(len(ordered) - index))
        for index, item in enumerate(ordered)
    )


def _prefer_coherent_trial(trials: list[_ArchetypeTrial]) -> _ArchetypeTrial:
    if len(trials) == 1:
        return trials[0]
    control, aligned = trials
    if (
        aligned.placement.accepted
        and (aligned.placement.diagnostics.targets_met
             or not control.placement.diagnostics.targets_met)
        and aligned.floor_area >= 0.95 * control.floor_area
    ):
        return aligned
    return control


def _choose_archetype_trial(trials: list[_ArchetypeTrial]) -> _ArchetypeTrial:
    # Keep strict coverage/FAR and spacing checks in the existing converger.
    # Prefer target-satisfying layouts; among layouts within 95% of the best
    # added floor area prefer larger buildings rather than many tiny ones.
    pool = [item for item in trials if item.placement.diagnostics.targets_met] or trials
    best_area = max(item.floor_area for item in pool)
    return max(
        (item for item in pool if item.floor_area >= 0.95 * best_area),
        key=lambda item: (
            round(item.mean_footprint, 6), item.coherent_grid, item.floor_area,
        ),
    )


def _has_mixed_bar_sizes(result: BuildingSourceStageResult) -> bool:
    return (
        result.archetype is BuildingArchetype.BAR
        and result.placement is not None
        and len({round(item.footprint_area_m2, 6) for item in result.placement.accepted}) > 1
    )


def _placed_footprints(
    result: BuildingSourceStageResult, working_srid: int,
) -> tuple[PlacedBuildingFootprint, ...]:
    if result.placement is None:
        return ()
    return tuple(
        PlacedBuildingFootprint(
            building_id=item.proposal_id, geometry=item.geometry, working_srid=working_srid,
        )
        for item in result.placement.accepted
    )


def _prefer_block_layout(
    parcels: list[BuildingSourceStageResult],
    block: BuildingSourceStageResult,
    targets: BuildingPlacementTargets,
) -> bool:
    if block.placement is None or not block.placement.accepted:
        return False
    old = tuple(
        proposal for result in parcels if result.placement is not None
        for proposal in result.placement.accepted
    )
    new = block.placement.accepted
    if not old:
        return True
    old_area = math.fsum(item.footprint_area_m2 for item in old)
    old_gfa = math.fsum(item.planning_floor_area_m2 for item in old)
    new_area = math.fsum(item.footprint_area_m2 for item in new)
    new_gfa = math.fsum(item.planning_floor_area_m2 for item in new)
    old_coverage, old_far = old_area / targets.site_area_m2, old_gfa / targets.site_area_m2
    old_met = (
        targets.coverage_lower_bound - 1e-9 <= old_coverage
        <= targets.coverage_upper_bound + 1e-9
        and targets.far_lower_bound - 1e-9 <= old_far <= targets.far_upper_bound + 1e-9
    )
    new_met = block.placement.diagnostics.targets_met
    if old_met and not new_met:
        return False
    if new_gfa < 0.95 * old_gfa or new_area < 0.95 * old_area:
        return False
    return (
        new_met and not old_met
        or new_area / len(new) > old_area / len(old) + 1e-9
        or new_gfa > 1.05 * old_gfa
    )


def _layout_groups(
    sources: tuple[_ResolvedBuildingSource, ...],
    blocks: BlocksAndParcelsStageOutput,
    config: BuildingConfig,
    *,
    enabled: bool,
) -> tuple[tuple[tuple[_ResolvedBuildingSource, ...], _ResolvedBuildingSource | None], ...]:
    """Offer a whole-block alternative only for complete homogeneous parcel partitions."""
    if not enabled:
        return tuple(((item,), None) for item in sources)
    by_block: dict[str, list[_ResolvedBuildingSource]] = {}
    for item in sources:
        by_block.setdefault(item.block_id, []).append(item)
    geometries = {
        item.cleaned_block.block_id: item.cleaned_block.geometry
        for item in blocks.association.blocks
    }
    alternatives: dict[str, _ResolvedBuildingSource] = {}
    for block_id, group in by_block.items():
        first = group[0]
        if any(
            item.source.source_kind is not BuildingEnvelopeSourceKind.PARCEL
            or item.zone_id != first.zone_id or item.zone_class is not first.zone_class
            for item in group
        ):
            continue
        if not any(
            _scope_allows(profile.placement_scope, BuildingEnvelopeSourceKind.BLOCK)
            for profile in config.eligible_archetypes(first.zone_class)
        ):
            continue
        geometry = geometries[block_id]
        partition = unary_union([item.source.geometry for item in group])
        if not partition.equals(geometry) or not math.isclose(
            math.fsum(item.site_area_m2 for item in group), geometry.area,
            rel_tol=1e-9, abs_tol=1e-6,
        ):
            continue
        # Never enlarge the union of buildable parcel masks.
        mask = unary_union([item.mask.geometry for item in group])
        alternatives[block_id] = _ResolvedBuildingSource(
            source=BuildingEnvelopeSource(
                block_id, BuildingEnvelopeSourceKind.BLOCK, geometry,
                first.source.working_srid,
            ),
            mask=BuildingDevelopableMask(mask, first.source.working_srid),
            block_id=block_id,
            zone_id=first.zone_id,
            zone_class=first.zone_class,
            frontages=tuple(frontage for item in group for frontage in item.frontages),
        )
    groups: list[
        tuple[tuple[_ResolvedBuildingSource, ...], _ResolvedBuildingSource | None]
    ] = []
    seen: set[str] = set()
    for item in sources:
        if item.block_id not in alternatives:
            groups.append(((item,), None))
        elif item.block_id not in seen:
            groups.append((tuple(by_block[item.block_id]), alternatives[item.block_id]))
            seen.add(item.block_id)
    return tuple(groups)


def _resolve_sources(
    blocks: BlocksAndParcelsStageOutput,
    *,
    building_config: BuildingConfig,
    working_srid: int,
) -> tuple[_ResolvedBuildingSource, ...]:
    parcels_by_block: dict[str, list[PlanningParcel]] = {}
    for parcel in blocks.subdivision.parcels:
        parcels_by_block.setdefault(parcel.block_id, []).append(parcel)

    sources: list[_ResolvedBuildingSource] = []
    for item in sorted(
        blocks.association.blocks,
        key=lambda value: value.cleaned_block.block_id,
    ):
        block_id = item.cleaned_block.block_id
        zone_id = item.association.zone_id
        zone_class = item.association.zone_class
        if zone_id is None or zone_class is None:
            continue
        profiles = building_config.eligible_archetypes(zone_class)
        parcel_allowed = any(
            _scope_allows(
                profile.placement_scope,
                BuildingEnvelopeSourceKind.PARCEL,
            )
            for profile in profiles
        )
        block_allowed = any(
            _scope_allows(
                profile.placement_scope,
                BuildingEnvelopeSourceKind.BLOCK,
            )
            for profile in profiles
        )
        block_parcels = tuple(
            sorted(
                parcels_by_block.get(block_id, ()),
                key=lambda parcel: parcel.parcel_id,
            )
        )
        if block_parcels and parcel_allowed:
            for parcel in block_parcels:
                zone_id = parcel.zone_id
                zone_class = parcel.zone_class
                if zone_id is None or zone_class is None:
                    continue
                sources.append(
                    _ResolvedBuildingSource(
                        source=BuildingEnvelopeSource(
                            source_id=parcel.parcel_id,
                            source_kind=BuildingEnvelopeSourceKind.PARCEL,
                            geometry=parcel.geometry,
                            working_srid=working_srid,
                        ),
                        mask=BuildingDevelopableMask(
                            geometry=parcel.buildable_envelope,
                            working_srid=working_srid,
                        ),
                        block_id=parcel.block_id,
                        zone_id=zone_id,
                        zone_class=zone_class,
                        frontages=tuple(
                            BuildingPlacementFrontage(
                                road_id=frontage.road_id,
                                geometry=frontage.geometry,
                            )
                            for frontage in parcel.frontages
                        ),
                    )
                )
            continue
        if block_allowed:
            sources.append(
                _ResolvedBuildingSource(
                    source=BuildingEnvelopeSource(
                        source_id=block_id,
                        source_kind=BuildingEnvelopeSourceKind.BLOCK,
                        geometry=item.cleaned_block.geometry,
                        working_srid=working_srid,
                    ),
                    mask=BuildingDevelopableMask(
                        geometry=item.cleaned_block.geometry,
                        working_srid=working_srid,
                    ),
                    block_id=block_id,
                    zone_id=zone_id,
                    zone_class=zone_class,
                    frontages=(),
                )
            )
    return tuple(
        sorted(sources, key=lambda item: item.source.source_id)
    )


def _block_refs(
    blocks: BlocksAndParcelsStageOutput,
) -> tuple[BuildingStageBlockRef, ...]:
    refs = []
    for item in blocks.association.blocks:
        association = item.association
        if association.zone_id is None or association.zone_class is None:
            continue
        refs.append(
            BuildingStageBlockRef(
                block_id=item.cleaned_block.block_id,
                zone_id=association.zone_id,
                zone_class=association.zone_class,
                area_m2=float(item.cleaned_block.geometry.area),
            )
        )
    return tuple(sorted(refs, key=lambda item: item.block_id))


def _select_archetype(
    *,
    source: _ResolvedBuildingSource,
    config: BuildingConfig,
    context: RunContext,
) -> BuildingArchetypeConfig:
    profiles = tuple(
        profile
        for profile in config.eligible_archetypes(source.zone_class)
        if _scope_allows(profile.placement_scope, source.source.source_kind)
    )
    if not profiles:
        raise ValueError(
            "no eligible building archetype for "
            f"{source.zone_class.value}/{source.source.source_kind.value}"
        )
    total_weight = math.fsum(profile.selection_weight for profile in profiles)
    rng = context.rng(
        "buildings.archetype:"
        f"{config.fingerprint}:{source.source.source_id}"
    )
    threshold = float(rng.random()) * total_weight
    cumulative = 0.0
    for profile in profiles:
        cumulative += profile.selection_weight
        if threshold < cumulative:
            return profile
    return profiles[-1]


def _scope_allows(
    scope: BuildingPlacementScope,
    source_kind: BuildingEnvelopeSourceKind,
) -> bool:
    if scope is BuildingPlacementScope.PARCEL_OR_BLOCK:
        return True
    if source_kind is BuildingEnvelopeSourceKind.PARCEL:
        return scope is BuildingPlacementScope.PARCEL
    return scope is BuildingPlacementScope.BLOCK


def _validate_strategy_spec(
    *,
    strategy: BuildingFootprintStrategy,
    stage_spec: BuildingArchetypeStageSpec,
    source_kind: BuildingEnvelopeSourceKind,
) -> None:
    spec = stage_spec.footprint_spec
    if strategy is BuildingFootprintStrategy.RECTANGULAR_POINT:
        if not isinstance(spec, RectangularPointFootprintSpec):
            raise ValueError(
                f"{stage_spec.archetype.value} requires rectangular/point spec"
            )
        return
    if strategy is BuildingFootprintStrategy.BAR:
        if not isinstance(spec, BarFootprintSpec):
            raise ValueError(f"{stage_spec.archetype.value} requires bar spec")
        return
    if not isinstance(spec, PerimeterCourtyardFootprintSpec):
        raise ValueError(
            f"{stage_spec.archetype.value} requires perimeter/courtyard spec"
        )
    if source_kind is not BuildingEnvelopeSourceKind.BLOCK:
        raise ValueError(
            "perimeter/courtyard archetypes require block placement scope"
        )
    if (
        strategy is BuildingFootprintStrategy.PERIMETER
        and spec.kind.value != "perimeter"
    ):
        raise ValueError("perimeter strategy requires perimeter footprint spec")
    if (
        strategy is BuildingFootprintStrategy.COURTYARD
        and spec.kind.value != "courtyard"
    ):
        raise ValueError("courtyard strategy requires courtyard footprint spec")


def _proposals_for_source(
    *,
    resolved: _ResolvedBuildingSource,
    envelope: BuildingEnvelopeResult,
    profile_strategy: BuildingFootprintStrategy,
    stage_spec: BuildingArchetypeStageSpec,
    candidate_generator: BuildingPlacementCandidateGenerator,
    orientation_strategy: BuildingOrientationStrategy,
    oriented_cache: dict[
        BuildingOrientationAxis | None,
        tuple[tuple[BuildingPlacementCandidate, BuildingOrientationResult], ...],
    ],
    working_srid: int,
    layout_axis: BuildingOrientationAxis | None = None,
    grid_origin: tuple[float, float] | None = None,
) -> tuple[tuple[BuildingPlacementProposal, ...], int]:
    spec = stage_spec.footprint_spec
    if profile_strategy in {
        BuildingFootprintStrategy.PERIMETER,
        BuildingFootprintStrategy.COURTYARD,
    }:
        assert isinstance(spec, PerimeterCourtyardFootprintSpec)
        result = PerimeterCourtyardFootprintStrategy(
            working_srid=working_srid
        ).create(
            envelope,
            spec=spec,
        )
        geometry = result.footprint_geometry
        if geometry is None:
            return (), 0
        return (
            (
                _proposal(
                    source_id=resolved.source.source_id,
                    archetype=stage_spec.archetype,
                    index=0,
                    geometry=geometry,
                    working_srid=working_srid,
                    stage_spec=stage_spec,
                ),
            ),
            0,
        )

    if layout_axis not in oriented_cache:
        buildable = envelope.buildable_geometry
        if buildable is None:
            raise ValueError("READY envelope must carry buildable geometry")
        candidates = candidate_generator.generate(
            envelope,
            frontages=frontages_on_envelope(buildable, resolved.frontages),
            grid_angle_degrees=layout_axis.angle_degrees if layout_axis is not None else 0.0,
            grid_origin=grid_origin,
        )
        frontage_axes = tuple(
            BuildingOrientationAxis(
                source=BuildingOrientationSource.FRONTAGE,
                source_ref=item.road_id,
                geometry=item.geometry,
                working_srid=working_srid,
            )
            for item in resolved.frontages
            if isinstance(item.geometry, LineString)
        )
        oriented_cache[layout_axis] = tuple(
            (candidate, orientation_strategy.orient(
                candidate, envelope=envelope, frontage_axes=frontage_axes,
                layout_axis=layout_axis,
            ))
            for candidate in candidates.candidates
        )
    oriented = oriented_cache[layout_axis]
    proposals: list[BuildingPlacementProposal] = []
    for index, (candidate, orientation) in enumerate(oriented):
        geometry = _candidate_footprint(
            candidate=candidate,
            envelope=envelope,
            orientation=orientation,
            strategy=profile_strategy,
            spec=spec,
            working_srid=working_srid,
        )
        if geometry is None:
            continue
        proposals.append(
            _proposal(
                source_id=resolved.source.source_id,
                archetype=stage_spec.archetype,
                index=index,
                geometry=geometry,
                working_srid=working_srid,
                stage_spec=stage_spec,
            )
        )
    return tuple(proposals), len(oriented)


def _candidate_footprint(
    *,
    candidate: BuildingPlacementCandidate,
    envelope: BuildingEnvelopeResult,
    orientation: BuildingOrientationResult,
    strategy: BuildingFootprintStrategy,
    spec: FootprintSpec,
    working_srid: int,
) -> BaseGeometry | None:
    if strategy is BuildingFootprintStrategy.RECTANGULAR_POINT:
        assert isinstance(spec, RectangularPointFootprintSpec)
        rectangular_result = RectangularPointFootprintStrategy(
            working_srid=working_srid
        ).create(
            candidate,
            envelope=envelope,
            spec=spec,
        )
        # Only the final oriented geometry must fit the buildable envelope.
        geometry: BaseGeometry = rectangular_result.proposed_geometry
        if not math.isclose(
            orientation.angle_degrees,
            0.0,
            rel_tol=0.0,
            abs_tol=1e-12,
        ):
            geometry = rotate(
                geometry,
                orientation.angle_degrees,
                origin=(candidate.point.x, candidate.point.y),
            )
        buildable = envelope.buildable_geometry
        if (
            buildable is None
            or not isinstance(geometry, Polygon)
            or not buildable.covers(geometry)
        ):
            return None
        return geometry

    assert strategy is BuildingFootprintStrategy.BAR
    assert isinstance(spec, BarFootprintSpec)
    axis = _bar_axis(
        candidate=candidate,
        orientation=orientation,
        spec=spec,
        working_srid=working_srid,
    )
    bar_result = BarFrontageFootprintStrategy(
        working_srid=working_srid
    ).create(
        candidate,
        envelope=envelope,
        axis=axis,
        spec=spec,
    )
    return bar_result.footprint_geometry


def _bar_axis(
    *,
    candidate: BuildingPlacementCandidate,
    orientation: BuildingOrientationResult,
    spec: BarFootprintSpec,
    working_srid: int,
) -> BarFootprintAxis:
    if (
        orientation.source is BuildingOrientationSource.FRONTAGE
        and orientation.axis.distance(candidate.point) <= 1e-6
    ):
        geometry = orientation.axis
        source = BarFootprintAxisSource.FRONTAGE
    else:
        angle = math.radians(orientation.angle_degrees)
        half = max(spec.length_m, spec.depth_m) * 2.0
        dx = math.cos(angle) * half
        dy = math.sin(angle) * half
        geometry = LineString(
            (
                (candidate.point.x - dx, candidate.point.y - dy),
                (candidate.point.x + dx, candidate.point.y + dy),
            )
        )
        source = (
            BarFootprintAxisSource.ROAD
            if orientation.source is BuildingOrientationSource.ROAD
            else BarFootprintAxisSource.BLOCK
        )
    return BarFootprintAxis(
        source=source,
        source_ref=orientation.source_ref,
        geometry=geometry,
        working_srid=working_srid,
    )


def _proposal(
    *,
    source_id: str,
    archetype: BuildingArchetype,
    index: int,
    geometry: BaseGeometry,
    working_srid: int,
    stage_spec: BuildingArchetypeStageSpec,
) -> BuildingPlacementProposal:
    token = (
        f"{source_id}|{archetype.value}|{index}"
    ).encode()
    digest = hashlib.blake2b(token, digest_size=10).hexdigest()
    return BuildingPlacementProposal(
        proposal_id=f"building:{digest}:{index:08d}",
        source_id=source_id,
        geometry=geometry,
        working_srid=working_srid,
        planning_floor_area_multiplier=(
            stage_spec.planning_floor_area_multiplier
        ),
        priority=stage_spec.priority,
    )


def _fingerprint(
    *,
    snapshot: TerritorySnapshot,
    context: RunContext,
    config: BuildingStageConfig,
    output: BuildingStageOutput,
    evaluator_ids: tuple[str, ...],
) -> StageFingerprint:
    parts: list[str | bytes] = [
        BuildingStage.name,
        BuildingStage.version,
        str(snapshot.snapshot_id),
        str(context.seed),
        config.building.fingerprint,
        config.attributes.fingerprint,
        repr(config.archetype_specs),
        repr(config.zone_targets),
        repr(config.envelope_policy),
        repr(config.candidate_policy),
        repr(config.orientation_policy),
        repr(config.spacing_policy),
        str(config.adaptive_archetype_selection),
        str(config.compare_block_layouts),
        str(config.reserve_school_sites),
        str(config.coherent_block_grid),
        "|".join(evaluator_ids),
        "|".join(ref.source_ref for ref in snapshot.buildings),
    ]
    for source in output.sources:
        parts.extend(
            (
                source.source_id,
                source.source_kind.value,
                source.zone_class.value,
                source.archetype.value if source.archetype is not None else "",
                source.envelope.status.value,
                str(source.candidate_count),
                str(source.proposal_count),
            )
        )
    for ownership in output.ownership:
        parts.extend(
            (
                ownership.building_id,
                ownership.source_id,
                ownership.block_id,
                ownership.zone_id,
                ownership.zone_class.value,
            )
        )
    for block in output.blocks:
        parts.extend(
            (
                block.block_id,
                block.zone_id,
                block.zone_class.value,
                repr(block.area_m2),
            )
        )
    for subject in output.area_subjects:
        parts.extend(
            (
                subject.building_id,
                subject.attributes.archetype.value,
                subject.attributes.use.value,
                str(subject.attributes.floors),
                subject.geometry.wkb,
            )
        )
    for site in output.reserved_school_sites:
        parts.append(site.candidate_id)
        if site.site_geometry is not None:
            parts.append(site.site_geometry.wkb)
        if site.school_building is not None:
            parts.append(site.school_building.wkb)
    return build_stage_fingerprint(*parts)
