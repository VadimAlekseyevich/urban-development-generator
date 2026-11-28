"""Preliminary school selection using a provisional built-form demand profile."""
from __future__ import annotations

from dataclasses import replace

from shapely.geometry.base import BaseGeometry

from core.urban_generator.demography import DemographicDemandProfile
from core.urban_generator.domain import NetworkBackend, RunContext, TerritorySnapshot
from core.urban_generator.infrastructure import (
    ExistingFacilitySourceRecord,
    InfrastructureCandidateGeometry,
)
from core.urban_generator.stages.blocks import BlocksAndParcelsStageOutput
from core.urban_generator.stages.buildings import BuildingStageOutput
from core.urban_generator.stages.demography import (
    DemographyStage,
    DemographyStageConfig,
    DemographyStageInput,
)
from core.urban_generator.stages.infrastructure import (
    InfrastructureStage,
    InfrastructureStageConfig,
    InfrastructureStageInput,
)


def forecast_school_demand(
    *, snapshot: TerritorySnapshot, context: RunContext,
    buildings: BuildingStageOutput, config: DemographyStageConfig,
) -> DemographicDemandProfile:
    """Use the same population allocation as the final stage, not vacant land area.

    The preview is discarded after school selection; final demographics are
    recalculated from the final buildings after reserving the selected sites.
    """
    return DemographyStage().execute(
        snapshot=snapshot, context=context,
        stage_input=DemographyStageInput(buildings=buildings), config=config,
    ).output.demand_profile


def reserve_school_sites(
    *, snapshot: TerritorySnapshot, context: RunContext,
    blocks: BlocksAndParcelsStageOutput, forecast: DemographicDemandProfile,
    config: InfrastructureStageConfig, network: NetworkBackend,
    fixed_facilities: tuple[ExistingFacilitySourceRecord, ...],
    fixed_building_footprints: tuple[BaseGeometry, ...],
    site_obstacles: tuple[BaseGeometry, ...] = (),
) -> tuple[InfrastructureCandidateGeometry, ...]:
    schools = tuple(item for item in config.infrastructure_types if item.code == "school.general")
    if not schools or not config.design_school_buildings:
        return ()
    if len(forecast.blocks) > config.candidate_policy.max_demands:
        return ()
    provisional = InfrastructureStage().execute(
        snapshot=snapshot, context=context,
        stage_input=InfrastructureStageInput(
            demand_profile=forecast, network=network,
            blocks=blocks.association, parcels=blocks.subdivision.parcels,
            fixed_facilities=fixed_facilities, fixed_building_footprints=fixed_building_footprints,
            site_obstacles=site_obstacles,
        ),
        config=replace(
            config, infrastructure_types=schools,
            mapping_rules=tuple(rule for rule in config.mapping_rules
                                if rule.infrastructure_type_code == "school.general"),
            skip_unmapped=True,
        ),
    ).output
    result = provisional.types[0]
    accepted = {item.candidate_ref.candidate_id for item in result.placement.accepted_facilities}
    return tuple(item for item in result.candidate_geometry.candidates
                 if item.candidate_id in accepted and item.school_building is not None)
