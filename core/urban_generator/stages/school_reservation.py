"""Bounded preliminary school selection using the existing S10 network model.

The area-weighted population is a forecast, never published as actual population.
"""
from __future__ import annotations

import math
from dataclasses import replace

from shapely.geometry.base import BaseGeometry

from core.urban_generator.blocks import BlockZoneAssociationResult, BlockZoneAssociationStatus
from core.urban_generator.demography import (
    BlockDemographicDemand,
    DemographicDemandCategory,
    DemographicDemandProfile,
    DemographicDemandSignal,
    DemographicDemandTotals,
    DemographicDemandUnit,
    DemographicScenario,
)
from core.urban_generator.domain import NetworkBackend, RunContext, TerritorySnapshot
from core.urban_generator.infrastructure import (
    ExistingFacilitySourceRecord,
    InfrastructureCandidateGeometry,
)
from core.urban_generator.stages.blocks import BlocksAndParcelsStageOutput
from core.urban_generator.stages.infrastructure import (
    InfrastructureStage,
    InfrastructureStageConfig,
    InfrastructureStageInput,
)
from core.urban_generator.zoning import ZoneClass


def forecast_school_demand(
    blocks: BlockZoneAssociationResult, scenario: DemographicScenario,
) -> DemographicDemandProfile | None:
    target = scenario.population_target.total_population
    if not target:
        return None
    eligible = tuple(sorted((
        item for item in blocks.blocks
        if item.association.status is BlockZoneAssociationStatus.ASSOCIATED
        and item.association.zone_class in (ZoneClass.RESIDENTIAL, ZoneClass.MIXED)
        and item.association.zone_id is not None
    ), key=lambda item: item.cleaned_block.block_id))
    total_area = math.fsum(item.cleaned_block.geometry.area for item in eligible)
    if not total_area:
        return None

    def signals(population: float) -> tuple[DemographicDemandSignal, ...]:
        people = DemographicDemandUnit.PEOPLE
        category = DemographicDemandCategory
        return (
            DemographicDemandSignal(category.POPULATION, population, people),
            *(DemographicDemandSignal(
                category.AGE_GROUP, population * group.share, people,
                demographic_group=group.code, min_age=group.min_age, max_age=group.max_age,
            ) for group in scenario.age_groups),
            DemographicDemandSignal(
                category.WORKFORCE, population * scenario.working_population_ratio, people,
            ),
            DemographicDemandSignal(category.JOBS, 0, DemographicDemandUnit.JOBS),
        )

    rows: list[BlockDemographicDemand] = []
    for item in eligible:
        association = item.association
        assert association.zone_id is not None and association.zone_class is not None
        rows.append(BlockDemographicDemand(
            item.cleaned_block.block_id, association.zone_id, association.zone_class,
            signals(target * item.cleaned_block.geometry.area / total_area),
        ))
    return DemographicDemandProfile(
        scenario.version, scenario.fingerprint, tuple(rows),
        DemographicDemandTotals(len(rows), signals(float(target))),
    )


def reserve_school_sites(
    *, snapshot: TerritorySnapshot, context: RunContext,
    blocks: BlocksAndParcelsStageOutput, scenario: DemographicScenario,
    config: InfrastructureStageConfig, network: NetworkBackend,
    fixed_facilities: tuple[ExistingFacilitySourceRecord, ...],
    fixed_building_footprints: tuple[BaseGeometry, ...],
    site_obstacles: tuple[BaseGeometry, ...] = (),
) -> tuple[InfrastructureCandidateGeometry, ...]:
    schools = tuple(item for item in config.infrastructure_types if item.code == "school.general")
    if not schools or not config.design_school_buildings:
        return ()
    forecast = forecast_school_demand(blocks.association, scenario)
    if forecast is None or len(forecast.blocks) > config.candidate_policy.max_demands:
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
