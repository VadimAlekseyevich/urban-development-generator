import uuid
from dataclasses import replace

from shapely.affinity import rotate
from shapely.geometry import LineString, box

from core.urban_generator.blocks import (
    BlockDevelopableArea,
    BlockFrontagePolicy,
    OversizedBlockSplitPolicy,
    ParcelSubdivisionPolicy,
    SliverCleanupPolicy,
)
from core.urban_generator.buildings import (
    BarFootprintSpec,
    BuildingArchetype,
    BuildingArchetypeConfig,
    BuildingAttributeConfig,
    BuildingAttributeRule,
    BuildingConfig,
    BuildingFootprintStrategy,
    BuildingOrientationAxis,
    BuildingOrientationSource,
    BuildingPlacementCandidateGenerator,
    BuildingPlacementCandidatePolicy,
    BuildingPlacementProposal,
    BuildingPlacementScope,
    BuildingSpacingPolicy,
    BuildingUse,
    PerimeterCourtyardFootprintSpec,
    PlacedBuildingFootprint,
    RectangularPointFootprintSpec,
)
from core.urban_generator.domain import (
    ConfigRef,
    CorrelationMetadata,
    ProjectRef,
    ProjectSettings,
    RunContext,
    RunMode,
    SnapshotLayerKind,
    SnapshotLayerRef,
    TerritorySnapshot,
    WorldStateContract,
)
from core.urban_generator.infrastructure import (
    InfrastructureCandidateGeometry,
    InfrastructureCandidateGeometryKind,
    InfrastructureCandidateSource,
)
from core.urban_generator.roads import NodedRoad, RoadGraphBuilder, RoadGraphInput
from core.urban_generator.stages.blocks import (
    BlocksAndParcelsStage,
    BlocksAndParcelsStageConfig,
    BlocksAndParcelsStageInput,
)
from core.urban_generator.stages.buildings import (
    BuildingArchetypeStageSpec,
    BuildingStage,
    BuildingStageConfig,
    BuildingStageInput,
    BuildingZoneTarget,
    _rank_grid_proposals,
)
from core.urban_generator.zoning import (
    GeneratedZoneRef,
    ZoneClass,
    generated_zone_uuid,
)

WORKING_SRID = 32637
RUN_ID = uuid.UUID("00000000-0000-0000-0000-000000000555")


def _snapshot() -> TerritorySnapshot:
    return TerritorySnapshot(
        snapshot_id=uuid.UUID("00000000-0000-0000-0000-000000000111"),
        project=ProjectRef(
            project_id=uuid.UUID("00000000-0000-0000-0000-000000000222")
        ),
        settings=ProjectSettings(working_srid=WORKING_SRID),
        boundary=SnapshotLayerRef(
            kind=SnapshotLayerKind.BOUNDARY,
            source_ref="synthetic:boundary:v1",
        ),
    )


def _context() -> RunContext:
    return RunContext(
        run_id=RUN_ID,
        mode=RunMode.FROM_SCRATCH,
        seed=2026,
        working_srid=WORKING_SRID,
        config_refs=(ConfigRef(name="generation", ref="synthetic:v1"),),
        correlation=CorrelationMetadata(correlation_id="buildings-stage-test"),
    )


def _square_graph(size: float = 10.0):
    return RoadGraphBuilder(working_srid=WORKING_SRID).build(
        (
            RoadGraphInput(
                road=NodedRoad(
                    road_id="generated:square",
                    parts=(
                        LineString(((0.0, 0.0), (size, 0.0))),
                        LineString(((size, 0.0), (size, size))),
                        LineString(((size, size), (0.0, size))),
                        LineString(((0.0, size), (0.0, 0.0))),
                    ),
                ),
                state=WorldStateContract.generated_for(RUN_ID),
            ),
        )
    )


def _blocks_output(snapshot: TerritorySnapshot, context: RunContext, size: float = 10.0):
    geometry = box(0.0, 0.0, size, size)
    zone_ref = GeneratedZoneRef(
        zone_id=str(
            generated_zone_uuid(
                RUN_ID,
                cell_index=0,
                seed_index=0,
            )
        ),
        cell_index=0,
        seed_index=0,
        zone_class=ZoneClass.RESIDENTIAL,
        geometry=geometry,
        area_m2=size * size,
        working_srid=WORKING_SRID,
    )
    return BlocksAndParcelsStage().execute(
        snapshot=snapshot,
        context=context,
        stage_input=BlocksAndParcelsStageInput(
            road_graph=_square_graph(size),
            developable_area=BlockDevelopableArea(
                project_boundary=geometry,
                developable_mask=geometry,
                working_srid=WORKING_SRID,
            ),
            generated_zone_refs=(zone_ref,),
        ),
        config=BlocksAndParcelsStageConfig(
            frontage_policy=BlockFrontagePolicy(
                access_tolerance_m=0.0,
                minimum_frontage_m=1.0,
            ),
            split_policy=OversizedBlockSplitPolicy(max_area_m2=2 * size * size),
            sliver_policy=SliverCleanupPolicy(min_area_m2=1.0),
            parcel_policy=ParcelSubdivisionPolicy(
                target_frontage_m=20.0,
                minimum_frontage_m=1.0,
                minimum_parcel_area_m2=10.0,
            ),
        ),
    ).output


def _config() -> BuildingStageConfig:
    return BuildingStageConfig(
        building=BuildingConfig(
            version="stage-v1",
            archetypes=(
                BuildingArchetypeConfig(
                    archetype=BuildingArchetype.POINT,
                    footprint_strategy=(
                        BuildingFootprintStrategy.RECTANGULAR_POINT
                    ),
                    placement_scope=BuildingPlacementScope.PARCEL,
                    allowed_zones=(ZoneClass.RESIDENTIAL,),
                ),
            ),
        ),
        attributes=BuildingAttributeConfig(
            version="attrs-v1",
            rules=(
                BuildingAttributeRule(
                    zone_class=ZoneClass.RESIDENTIAL,
                    archetype=BuildingArchetype.POINT,
                    use=BuildingUse.RESIDENTIAL,
                    min_floors=2,
                    max_floors=2,
                ),
            ),
        ),
        archetype_specs=(
            BuildingArchetypeStageSpec(
                archetype=BuildingArchetype.POINT,
                footprint_spec=RectangularPointFootprintSpec.point(
                    size_m=2.0
                ),
                planning_floor_area_multiplier=2.0,
            ),
        ),
        zone_targets=(
            BuildingZoneTarget(
                zone_class=ZoneClass.RESIDENTIAL,
                target_coverage_ratio=0.16,
                target_far=0.32,
                coverage_tolerance=0.0,
                far_tolerance=0.0,
            ),
        ),
        candidate_policy=BuildingPlacementCandidatePolicy(
            grid_spacing_m=5.0,
            frontage_spacing_m=5.0,
            include_frontage=False,
        ),
        spacing_policy=BuildingSpacingPolicy(minimum_gap_m=0.0),
    )


def test_building_stage_composes_s08_pipeline_deterministically() -> None:
    snapshot = _snapshot()
    context = _context()
    stage_input = BuildingStageInput(
        blocks=_blocks_output(snapshot, context)
    )
    stage = BuildingStage()

    result = stage.execute(
        snapshot=snapshot,
        context=context,
        stage_input=stage_input,
        config=_config(),
    )

    assert len(result.output.sources) == 1
    assert len(result.output.accepted_proposals) == 4
    assert result.output.sources[0].archetype is BuildingArchetype.POINT
    assert result.output.sources[0].placement is not None
    assert result.output.sources[0].placement.diagnostics.targets_met is True
    assert result.output.area_metrics.summary.coverage_ratio == 0.16
    assert result.output.area_metrics.summary.far == 0.32
    assert all(
        item.attributes.floors == 2
        for item in result.output.area_subjects
    )
    assert result.output.fixed_building_refs == ()
    assert len(result.output.ownership) == 4
    assert {item.block_id for item in result.output.ownership} == {
        result.output.blocks[0].block_id
    }
    assert {item.zone_id for item in result.output.ownership} == {
        result.output.blocks[0].zone_id
    }

    repeated = stage.execute(
        snapshot=snapshot,
        context=context,
        stage_input=stage_input,
        config=_config(),
    )
    assert repeated.fingerprint == result.fingerprint
    assert tuple(
        item.building_id for item in repeated.output.area_subjects
    ) == tuple(item.building_id for item in result.output.area_subjects)



def test_building_stage_expansion_preserves_fixed_refs_and_spacing_state() -> None:
    snapshot = TerritorySnapshot(
        snapshot_id=uuid.UUID("00000000-0000-0000-0000-000000000112"),
        project=ProjectRef(
            project_id=uuid.UUID("00000000-0000-0000-0000-000000000222")
        ),
        settings=ProjectSettings(working_srid=WORKING_SRID),
        boundary=SnapshotLayerRef(
            kind=SnapshotLayerKind.BOUNDARY,
            source_ref="synthetic:boundary:v1",
        ),
        buildings=(
            SnapshotLayerRef(
                kind=SnapshotLayerKind.BUILDINGS,
                source_ref="synthetic:fixed-buildings:v1",
            ),
        ),
    )
    context = RunContext(
        run_id=RUN_ID,
        mode=RunMode.EXPANSION,
        seed=2026,
        working_srid=WORKING_SRID,
        config_refs=(ConfigRef(name="generation", ref="synthetic:v1"),),
        correlation=CorrelationMetadata(
            correlation_id="buildings-stage-expansion-test"
        ),
    )
    fixed = PlacedBuildingFootprint(
        building_id="fixed:building:one",
        geometry=box(1.5, 1.5, 3.5, 3.5),
        working_srid=WORKING_SRID,
    )

    result = BuildingStage().execute(
        snapshot=snapshot,
        context=context,
        stage_input=BuildingStageInput(
            blocks=_blocks_output(snapshot, context),
            existing_footprints=(fixed,),
        ),
        config=_config(),
    )

    assert result.output.fixed_building_refs == snapshot.buildings
    assert all(
        proposal.geometry.intersection(fixed.geometry).area == 0.0
        for proposal in result.output.accepted_proposals
    )


def _adaptive_config(length: float, *, alternatives: tuple[BarFootprintSpec, ...] = ()):
    original = _config()
    return replace(
        original,
        building=replace(original.building, archetypes=original.building.archetypes + (
            BuildingArchetypeConfig(
                archetype=BuildingArchetype.BAR,
                footprint_strategy=BuildingFootprintStrategy.BAR,
                placement_scope=BuildingPlacementScope.PARCEL,
                allowed_zones=(ZoneClass.RESIDENTIAL,),
            ),
        )),
        attributes=replace(original.attributes, rules=original.attributes.rules + (
            BuildingAttributeRule(
                zone_class=ZoneClass.RESIDENTIAL, archetype=BuildingArchetype.BAR,
                use=BuildingUse.RESIDENTIAL, min_floors=2, max_floors=2,
            ),
        )),
        archetype_specs=original.archetype_specs + (
            BuildingArchetypeStageSpec(
                archetype=BuildingArchetype.BAR,
                footprint_spec=BarFootprintSpec(length_m=length, depth_m=2),
                planning_floor_area_multiplier=2,
                alternative_footprint_specs=alternatives,
            ),
        ),
        adaptive_archetype_selection=True,
    )


def test_adaptive_placement_falls_back_when_large_bar_does_not_fit() -> None:
    snapshot, context = _snapshot(), _context()
    result = BuildingStage().execute(
        snapshot=snapshot, context=context,
        stage_input=BuildingStageInput(blocks=_blocks_output(snapshot, context)),
        config=_adaptive_config(20),
    )
    assert len(result.output.accepted_proposals) == 4
    assert result.output.sources[0].archetype is BuildingArchetype.POINT
    assert result.output.area_metrics.summary.coverage_ratio == 0.16


def test_adaptive_placement_prefers_fewer_larger_buildings_with_same_coverage() -> None:
    snapshot, context = _snapshot(), _context()
    stage_input = BuildingStageInput(blocks=_blocks_output(snapshot, context))
    config = _adaptive_config(20, alternatives=(BarFootprintSpec(length_m=4, depth_m=2),))
    result = BuildingStage().execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    )
    assert len(result.output.accepted_proposals) == 2
    assert result.output.sources[0].archetype is BuildingArchetype.BAR
    assert result.output.area_metrics.summary.coverage_ratio == 0.16
    assert result.output.area_metrics.summary.far == 0.32
    assert result.fingerprint == BuildingStage().execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    ).fingerprint


def test_whole_block_layout_replaces_parcels_without_double_counting_area() -> None:
    snapshot, context = _snapshot(), _context()
    blocks = _blocks_output(snapshot, context, size=40.0)
    assert len(blocks.subdivision.parcels) >= 2
    original = _config()
    config = replace(
        original,
        building=replace(original.building, archetypes=original.building.archetypes + (
            BuildingArchetypeConfig(
                archetype=BuildingArchetype.COURTYARD,
                footprint_strategy=BuildingFootprintStrategy.COURTYARD,
                placement_scope=BuildingPlacementScope.BLOCK,
                allowed_zones=(ZoneClass.RESIDENTIAL,),
            ),
        )),
        attributes=replace(original.attributes, rules=original.attributes.rules + (
            BuildingAttributeRule(
                zone_class=ZoneClass.RESIDENTIAL, archetype=BuildingArchetype.COURTYARD,
                use=BuildingUse.RESIDENTIAL, min_floors=2, max_floors=2,
            ),
        )),
        archetype_specs=original.archetype_specs + (
            BuildingArchetypeStageSpec(
                archetype=BuildingArchetype.COURTYARD,
                footprint_spec=PerimeterCourtyardFootprintSpec.courtyard(
                    edge_setback_m=4, wing_depth_m=3,
                ),
                planning_floor_area_multiplier=2,
            ),
        ),
        zone_targets=(BuildingZoneTarget(
            zone_class=ZoneClass.RESIDENTIAL, target_coverage_ratio=348 / 1600,
            target_far=696 / 1600,
        ),),
        adaptive_archetype_selection=True,
        compare_block_layouts=True,
    )
    stage_input = BuildingStageInput(blocks=blocks)
    control = BuildingStage().execute(
        snapshot=snapshot, context=context, stage_input=stage_input,
        config=replace(config, compare_block_layouts=False),
    )
    result = BuildingStage().execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    )
    assert len(control.output.sources) >= 2
    assert len(result.output.sources) == 1
    assert len(result.output.area_subjects) == 1
    subject = result.output.area_subjects[0]
    assert subject.attributes.archetype is BuildingArchetype.COURTYARD
    assert subject.geometry.area == 348
    assert result.output.area_metrics.summary.coverage_ratio == 348 / 1600
    assert subject.attributes.source_id == result.output.blocks[0].block_id
    diagnostic = next(item for item in result.diagnostics
                      if item.code == "buildings.archetype_trials")
    assert "'courtyard': 1" in diagnostic.message
    assert result.fingerprint == BuildingStage().execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    ).fingerprint


def test_school_reservation_excludes_buildings_without_changing_site_denominator() -> None:
    snapshot, context = _snapshot(), _context()
    blocks = _blocks_output(snapshot, context, size=40.0)
    config = replace(_config(), reserve_school_sites=True)
    control = BuildingStage().execute(
        snapshot=snapshot, context=context, stage_input=BuildingStageInput(blocks=blocks),
        config=config,
    )
    first = control.output.accepted_proposals[0].geometry
    parcel = blocks.subdivision.parcels[0]
    site = first.buffer(0.1)
    reservation = InfrastructureCandidateGeometry(
        candidate_id="school.general:block:reserved", infrastructure_type_code="school.general",
        source_kind=InfrastructureCandidateSource.BLOCK, source_id=parcel.block_id,
        zone_class=ZoneClass.MIXED, working_srid=context.working_srid,
        anchor=site.representative_point(), kind=InfrastructureCandidateGeometryKind.SITE,
        site_geometry=site, site_area_m2=site.area, school_building=first,
        block_id=parcel.block_id, zone_id=parcel.zone_id,
    )
    result = BuildingStage().execute(
        snapshot=snapshot, context=context,
        stage_input=BuildingStageInput(blocks=blocks, reserved_school_sites=(reservation,)),
        config=config,
    )
    assert result.output.reserved_school_sites == (reservation,)
    assert any(item.code == "buildings.archetype_trials" for item in result.diagnostics)
    assert all(not item.geometry.intersects(site) for item in result.output.accepted_proposals)
    assert result.output.area_metrics.summary.site_area_m2 == (
        control.output.area_metrics.summary.site_area_m2
    )
    assert result.fingerprint != control.fingerprint


def test_coherent_grid_stage_retains_coverage_and_deterministic_selection() -> None:
    snapshot, context = _snapshot(), _context()
    stage_input = BuildingStageInput(blocks=_blocks_output(snapshot, context))
    stage = BuildingStage()
    control = stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=_config(),
    )
    config = replace(_config(), coherent_block_grid=True)
    result = stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    )
    assert len(result.output.accepted_proposals) == len(control.output.accepted_proposals)
    assert result.output.area_metrics.summary.coverage_ratio == 0.16
    assert result.output.area_metrics.summary.far == 0.32
    assert result.output.sources[0].coherent_grid
    assert any(item.code == "buildings.coherent_grid" for item in result.diagnostics)
    assert result.fingerprint == stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    ).fingerprint


def test_adaptive_bar_layout_combines_sizes_to_meet_exact_density_target() -> None:
    snapshot, context = _snapshot(), _context()
    stage_input = BuildingStageInput(blocks=_blocks_output(snapshot, context))
    config = replace(
        _adaptive_config(4, alternatives=(BarFootprintSpec(length_m=3, depth_m=2),)),
        zone_targets=(BuildingZoneTarget(
            zone_class=ZoneClass.RESIDENTIAL, target_coverage_ratio=0.14,
            target_far=0.28, coverage_tolerance=0, far_tolerance=0,
        ),),
    )
    stage = BuildingStage()
    result = stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    )
    assert result.output.sources[0].archetype is BuildingArchetype.BAR
    placement = result.output.sources[0].placement
    assert placement is not None and placement.diagnostics.targets_met
    assert sorted(item.footprint_area_m2 for item in placement.accepted) == [6, 8]
    assert placement.accepted[0].geometry.intersection(placement.accepted[1].geometry).area == 0
    assert len({item.proposal_id for item in placement.accepted}) == 2
    diagnostic = next(item for item in result.diagnostics
                      if item.code == "buildings.mixed_bar_sizes")
    assert diagnostic.message.endswith(": 1")
    assert result.fingerprint == stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    ).fingerprint


def test_adaptive_coherent_bar_trials_include_orthogonal_layout() -> None:
    snapshot, context = _snapshot(), _context()
    stage_input = BuildingStageInput(blocks=_blocks_output(snapshot, context))
    config = replace(_adaptive_config(4), coherent_block_grid=True)
    stage = BuildingStage()
    result = stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    )
    diagnostic = next(item for item in result.diagnostics
                      if item.code == "buildings.archetype_trials")
    assert "'bar': 3" in diagnostic.message
    assert any(item.code == "buildings.cross_grid" for item in result.diagnostics)
    assert result.output.area_metrics.summary.coverage_ratio == 0.16
    assert result.fingerprint == stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    ).fingerprint


def test_adaptive_compact_buildings_replace_four_small_houses_at_equal_density() -> None:
    snapshot, context = _snapshot(), _context()
    stage_input = BuildingStageInput(blocks=_blocks_output(snapshot, context))
    original = _config()
    spec = original.archetype_specs[0]
    config = replace(
        original,
        adaptive_archetype_selection=True,
        archetype_specs=(replace(
            spec, footprint_spec=RectangularPointFootprintSpec.point(size_m=4),
            alternative_footprint_specs=(spec.footprint_spec,),
        ),),
    )
    stage = BuildingStage()
    control = stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=original,
    )
    result = stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    )
    assert len(control.output.accepted_proposals) == 4
    assert len(result.output.accepted_proposals) == 1
    assert result.output.area_metrics.summary.coverage_ratio == 0.16
    assert result.output.area_metrics.summary.far == 0.32
    assert result.output.accepted_proposals[0].geometry.area == 16
    assert result.fingerprint == stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    ).fingerprint


def test_grid_priority_follows_rotated_rows_and_preserves_primary_priority() -> None:
    origin = (100.0, 200.0)
    angle = 30.0
    axis = BuildingOrientationAxis(
        BuildingOrientationSource.ROAD, "road:test",
        rotate(LineString(((100, 200), (140, 200))), angle, origin=origin),
        WORKING_SRID,
    )
    drafts = (
        ("a", 20, 20, 1),
        ("b", 20, 0, 1),
        ("c", 0, 0, 1),
        ("d", 0, 20, 2),
    )
    proposals = tuple(
        BuildingPlacementProposal(
            proposal_id=f"building:{name}", source_id="block:test",
            geometry=rotate(box(99 + x, 199 + y, 101 + x, 201 + y), angle, origin=origin),
            working_srid=WORKING_SRID, priority=priority,
        )
        for name, x, y, priority in drafts
    )
    ranked = _rank_grid_proposals(proposals, axis=axis, origin=origin)
    assert [item.proposal_id for item in ranked] == [
        "building:d", "building:c", "building:b", "building:a",
    ]
    assert [item.priority for item in ranked] == [4, 3, 2, 1]
    assert ranked == _rank_grid_proposals(tuple(reversed(proposals)), axis=axis, origin=origin)


def test_coherent_grid_fills_one_row_before_next_at_partial_density() -> None:
    snapshot, context = _snapshot(), _context()
    stage_input = BuildingStageInput(blocks=_blocks_output(snapshot, context))
    original = _config()
    config = replace(
        original, coherent_block_grid=True,
        zone_targets=(replace(
            original.zone_targets[0], target_coverage_ratio=0.08, target_far=0.16,
        ),),
    )
    stage = BuildingStage()
    result = stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    )
    source = result.output.sources[0]
    assert source.coherent_grid
    assert source.placement is not None and source.placement.diagnostics.targets_met
    first, second = [item.geometry.centroid for item in source.placement.accepted]
    assert abs(first.x - second.x) < 1e-6 or abs(first.y - second.y) < 1e-6
    assert abs(first.distance(second) - 5) < 1e-6
    assert result.output.area_metrics.summary.coverage_ratio == 0.08
    assert any(item.code == "buildings.residential_morphology" for item in result.diagnostics)
    assert result.fingerprint == stage.execute(
        snapshot=snapshot, context=context, stage_input=stage_input, config=config,
    ).fingerprint


def test_open_l_building_replaces_small_parcel_houses_at_same_block_density() -> None:
    snapshot, context = _snapshot(), _context()
    blocks = _blocks_output(snapshot, context, size=40)
    original = _config()
    config = replace(
        original,
        building=replace(original.building, archetypes=original.building.archetypes + (
            BuildingArchetypeConfig(
                archetype=BuildingArchetype.PERIMETER,
                footprint_strategy=BuildingFootprintStrategy.PERIMETER,
                placement_scope=BuildingPlacementScope.BLOCK,
                allowed_zones=(ZoneClass.RESIDENTIAL,),
            ),
        )),
        attributes=replace(original.attributes, rules=original.attributes.rules + (
            BuildingAttributeRule(
                zone_class=ZoneClass.RESIDENTIAL, archetype=BuildingArchetype.PERIMETER,
                use=BuildingUse.RESIDENTIAL, min_floors=2, max_floors=2,
            ),
        )),
        archetype_specs=original.archetype_specs + (
            BuildingArchetypeStageSpec(
                archetype=BuildingArchetype.PERIMETER,
                footprint_spec=replace(
                    PerimeterCourtyardFootprintSpec.perimeter(
                        edge_setback_m=2, wing_depth_m=5, opening_width_m=6,
                    ),
                    require_usable_court=True,
                ),
                planning_floor_area_multiplier=2,
            ),
        ),
        zone_targets=(BuildingZoneTarget(
            zone_class=ZoneClass.RESIDENTIAL, target_coverage_ratio=0.14,
            target_far=0.28, coverage_tolerance=0, far_tolerance=0,
        ),),
        adaptive_archetype_selection=True, compare_block_layouts=True,
    )
    stage = BuildingStage()
    result = stage.execute(
        snapshot=snapshot, context=context,
        stage_input=BuildingStageInput(blocks=blocks), config=config,
    )
    assert len(result.output.accepted_proposals) == 1
    assert result.output.sources[0].wing_form == "l"
    assert abs(result.output.accepted_proposals[0].geometry.area - 224) < 1e-6
    assert abs(result.output.area_metrics.summary.coverage_ratio - 0.14) < 1e-9
    assert abs(result.output.area_metrics.summary.far - 0.28) < 1e-9
    assert result.fingerprint == stage.execute(
        snapshot=snapshot, context=context,
        stage_input=BuildingStageInput(blocks=blocks), config=config,
    ).fingerprint


def test_adaptive_sizes_reuse_the_same_candidate_lattice(monkeypatch) -> None:
    original = BuildingPlacementCandidateGenerator.generate
    calls = []

    def track(self, envelope, **kwargs):
        calls.append(envelope.source_id)
        return original(self, envelope, **kwargs)

    monkeypatch.setattr(BuildingPlacementCandidateGenerator, "generate", track)
    snapshot, context = _snapshot(), _context()
    result = BuildingStage().execute(
        snapshot=snapshot, context=context,
        stage_input=BuildingStageInput(blocks=_blocks_output(snapshot, context)),
        config=_adaptive_config(20, alternatives=(BarFootprintSpec(length_m=4, depth_m=2),)),
    )
    assert len(calls) == len(set(calls))
    assert calls
    assert len(result.output.accepted_proposals) == 2
    assert result.output.sources[0].archetype is BuildingArchetype.BAR
