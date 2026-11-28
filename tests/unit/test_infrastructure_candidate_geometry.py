from __future__ import annotations

from dataclasses import replace

import pytest
from shapely.affinity import rotate, translate
from shapely.geometry import Polygon, box
from shapely.strtree import STRtree

from core.urban_generator.demography import DemographicDemandCategory
from core.urban_generator.infrastructure import (
    InfrastructureCandidatePolicy,
    InfrastructureCandidateSiteDiagnostics,
    InfrastructureCandidateSiteResult,
    InfrastructureCandidateSource,
    InfrastructureCategory,
    InfrastructureDemandModel,
    InfrastructureSiteCandidate,
    InfrastructureType,
)
from core.urban_generator.infrastructure.site_geometry import (
    InfrastructureCandidateGeometryBuilder,
    InfrastructureCandidateGeometryError,
    InfrastructureCandidateGeometryKind,
    _site_within_source,
)
from core.urban_generator.zoning import ZoneClass

WORKING_SRID = 3857


def _type(
    *,
    code: str = "school.general",
    target_site_area_m2: float = 2500.0,
) -> InfrastructureType:
    return InfrastructureType(
        version="infrastructure-v1",
        code=code,
        category=InfrastructureCategory.EDUCATION,
        demand_model=InfrastructureDemandModel(
            signal=DemographicDemandCategory.AGE_GROUP,
            demand_rate=0.5,
            demographic_group="child",
        ),
        capacity=500.0,
        max_network_distance_m=1500.0,
        allowed_zones=(ZoneClass.PUBLIC, ZoneClass.MIXED),
        minimum_site_area_m2=500.0,
        target_site_area_m2=target_site_area_m2,
        candidate_policy=InfrastructureCandidatePolicy(
            sources=(
                InfrastructureCandidateSource.BLOCK,
                InfrastructureCandidateSource.PARCEL,
                InfrastructureCandidateSource.BUILDING,
            )
        ),
    )


def _candidate(
    source_kind: InfrastructureCandidateSource,
    source_id: str,
    *,
    geometry,
    zone_id: str | None = "zone-public",
    block_id: str | None = None,
) -> InfrastructureSiteCandidate:
    if source_kind is InfrastructureCandidateSource.BLOCK:
        block_id = source_id
    if source_kind is InfrastructureCandidateSource.BUILDING:
        zone_id = None
        block_id = None
    return InfrastructureSiteCandidate(
        candidate_id=f"school.general:{source_kind.value}:{source_id}",
        infrastructure_type_code="school.general",
        source_kind=source_kind,
        source_id=source_id,
        zone_class=ZoneClass.PUBLIC,
        working_srid=WORKING_SRID,
        source_geometry=geometry,
        available_area_m2=float(geometry.area),
        anchor=geometry.representative_point(),
        zone_id=zone_id,
        block_id=block_id,
    )


def _result(
    candidates: tuple[InfrastructureSiteCandidate, ...],
) -> InfrastructureCandidateSiteResult:
    return InfrastructureCandidateSiteResult(
        infrastructure_type_code="school.general",
        working_srid=WORKING_SRID,
        candidates=tuple(sorted(candidates, key=lambda item: item.candidate_id)),
        diagnostics=InfrastructureCandidateSiteDiagnostics(
            block_input_count=sum(
                item.source_kind is InfrastructureCandidateSource.BLOCK
                for item in candidates
            ),
            parcel_input_count=sum(
                item.source_kind is InfrastructureCandidateSource.PARCEL
                for item in candidates
            ),
            building_input_count=sum(
                item.source_kind is InfrastructureCandidateSource.BUILDING
                for item in candidates
            ),
            candidate_count=len(candidates),
            skipped_unzoned_count=0,
            skipped_disallowed_zone_count=0,
        ),
    )


def test_block_candidate_materializes_target_area_polygon() -> None:
    source = box(0, 0, 100, 100)
    candidate = _candidate(
        InfrastructureCandidateSource.BLOCK,
        "block-1",
        geometry=source,
    )

    result = InfrastructureCandidateGeometryBuilder().build(
        _result((candidate,)),
        infrastructure_type=_type(target_site_area_m2=2500.0),
    )

    geometry = result.candidates[0]
    assert geometry.kind is InfrastructureCandidateGeometryKind.SITE
    assert geometry.host_building_id is None
    assert geometry.site_geometry is not None
    assert geometry.site_area_m2 == pytest.approx(2500.0, rel=1e-6)
    assert source.covers(geometry.site_geometry)
    assert geometry.site_geometry.covers(geometry.anchor)
    assert geometry.site_geometry.geom_type in {"Polygon", "MultiPolygon"}
    assert result.diagnostics.clipped_site_count == 1
    assert result.diagnostics.full_source_site_count == 0


def test_parcel_candidate_uses_full_source_when_target_is_larger() -> None:
    source = box(0, 0, 20, 20)
    candidate = _candidate(
        InfrastructureCandidateSource.PARCEL,
        "parcel-1",
        geometry=source,
        block_id="block-1",
    )

    result = InfrastructureCandidateGeometryBuilder().build(
        _result((candidate,)),
        infrastructure_type=_type(target_site_area_m2=2500.0),
    )

    geometry = result.candidates[0]
    assert geometry.kind is InfrastructureCandidateGeometryKind.SITE
    assert geometry.site_geometry is source
    assert geometry.site_area_m2 == pytest.approx(400.0)
    assert geometry.block_id == "block-1"
    assert geometry.zone_id == "zone-public"
    assert result.diagnostics.clipped_site_count == 0
    assert result.diagnostics.full_source_site_count == 1


def test_building_candidate_becomes_explicit_host_reference() -> None:
    source = box(0, 0, 30, 20)
    candidate = _candidate(
        InfrastructureCandidateSource.BUILDING,
        "building-1",
        geometry=source,
    )

    result = InfrastructureCandidateGeometryBuilder().build(
        _result((candidate,)),
        infrastructure_type=_type(),
    )

    geometry = result.candidates[0]
    assert geometry.kind is InfrastructureCandidateGeometryKind.HOST_BUILDING
    assert geometry.host_building_id == "building-1"
    assert geometry.site_geometry is None
    assert geometry.site_area_m2 is None
    assert result.diagnostics.host_building_count == 1
    assert result.diagnostics.polygon_site_count == 0


def test_mixed_result_has_no_point_only_candidate() -> None:
    block = _candidate(
        InfrastructureCandidateSource.BLOCK,
        "block-1",
        geometry=box(0, 0, 100, 100),
    )
    parcel = _candidate(
        InfrastructureCandidateSource.PARCEL,
        "parcel-1",
        geometry=box(120, 0, 170, 50),
        block_id="block-2",
    )
    building = _candidate(
        InfrastructureCandidateSource.BUILDING,
        "building-1",
        geometry=box(200, 0, 220, 20),
    )

    result = InfrastructureCandidateGeometryBuilder().build(
        _result((block, parcel, building)),
        infrastructure_type=_type(),
    )

    for item in result.candidates:
        if item.kind is InfrastructureCandidateGeometryKind.SITE:
            assert item.site_geometry is not None
            assert item.site_area_m2 is not None
        else:
            assert item.host_building_id is not None
    assert result.diagnostics.candidate_count == 3
    assert result.diagnostics.polygon_site_count == 2
    assert result.diagnostics.host_building_count == 1


def test_geometry_builder_is_deterministic() -> None:
    candidate = _candidate(
        InfrastructureCandidateSource.BLOCK,
        "block-1",
        geometry=box(0, 0, 100, 100),
    )
    builder = InfrastructureCandidateGeometryBuilder()
    source = _result((candidate,))

    first = builder.build(source, infrastructure_type=_type())
    second = builder.build(source, infrastructure_type=_type())

    assert first == second


def test_candidate_type_must_match_infrastructure_type() -> None:
    candidate = _candidate(
        InfrastructureCandidateSource.BLOCK,
        "block-1",
        geometry=box(0, 0, 100, 100),
    )

    with pytest.raises(
        InfrastructureCandidateGeometryError,
        match="must match InfrastructureType",
    ):
        InfrastructureCandidateGeometryBuilder().build(
            _result((candidate,)),
            infrastructure_type=_type(code="clinic.primary"),
        )


def test_search_iterations_must_be_positive() -> None:
    with pytest.raises(InfrastructureCandidateGeometryError):
        InfrastructureCandidateGeometryBuilder(search_iterations=0)


def test_site_metadata_preserves_source_and_zone_context() -> None:
    candidate = _candidate(
        InfrastructureCandidateSource.PARCEL,
        "parcel-42",
        geometry=box(0, 0, 100, 80),
        zone_id="zone-7",
        block_id="block-9",
    )

    result = InfrastructureCandidateGeometryBuilder().build(
        _result((candidate,)),
        infrastructure_type=_type(),
    )

    geometry = result.candidates[0]
    assert geometry.candidate_id == candidate.candidate_id
    assert geometry.source_kind is InfrastructureCandidateSource.PARCEL
    assert geometry.source_id == "parcel-42"
    assert geometry.zone_class is ZoneClass.PUBLIC
    assert geometry.zone_id == "zone-7"
    assert geometry.block_id == "block-9"
    assert geometry.working_srid == WORKING_SRID


@pytest.mark.parametrize("angle", [15, 25, 35, 40, 60, 70])
def test_rotated_projected_school_site_handles_overlay_roundoff(angle: int) -> None:
    source = translate(rotate(box(0, 0, 90, 50), angle), 500_000, 6_050_000)
    candidate = _candidate(InfrastructureCandidateSource.BLOCK, "block-utm", geometry=source)
    result = InfrastructureCandidateGeometryBuilder().build(
        _result((candidate,)), infrastructure_type=_type(target_site_area_m2=3000),
    )
    site = result.candidates[0].site_geometry
    assert site is not None
    assert site.is_valid and site.covers(candidate.anchor)
    assert site.area == pytest.approx(3000, rel=1e-6)
    assert source.buffer(1e-7).covers(site)
    assert site.difference(source).area <= 1e-6


def test_site_containment_still_rejects_real_exterior_geometry() -> None:
    source = box(0, 0, 100, 100)
    assert _site_within_source(source, box(0, 0, 10, 10))
    assert not _site_within_source(source, box(-0.0001, 0, 10, 10))
    assert not _site_within_source(source, box(-1, 0, 10, 10))


def test_occupied_central_site_searches_free_part_without_moving_buildings() -> None:
    source = box(0, 0, 100, 100)
    obstacle = box(35, 0, 65, 100)
    candidate = _candidate(InfrastructureCandidateSource.BLOCK, "block-free", geometry=source)
    builder = InfrastructureCandidateGeometryBuilder()
    initial = builder.build(_result((candidate,)), infrastructure_type=_type()).candidates[0]
    assert initial.site_geometry is not None and initial.site_geometry.intersects(obstacle)
    result = builder.build(
        _result((candidate,)), infrastructure_type=_type(), occupied=STRtree([obstacle]),
    )
    site = result.candidates[0].site_geometry
    assert site is not None
    assert site.area == pytest.approx(2500, rel=1e-6)
    assert source.covers(site)
    assert not site.intersects(obstacle)
    assert result.candidates[0].source_id == candidate.source_id
    assert result == builder.build(
        _result((candidate,)), infrastructure_type=_type(), occupied=STRtree([obstacle]),
    )


def test_no_free_site_does_not_remove_occupancy_constraint() -> None:
    source = box(0, 0, 100, 100)
    candidate = _candidate(InfrastructureCandidateSource.BLOCK, "block-full", geometry=source)
    builder = InfrastructureCandidateGeometryBuilder()
    original = builder.build(_result((candidate,)), infrastructure_type=_type())
    assert builder.build(
        _result((candidate,)), infrastructure_type=_type(), occupied=STRtree([source]),
    ) == original


def test_clear_original_site_is_not_recentered() -> None:
    source = box(0, 0, 100, 100)
    candidate = _candidate(InfrastructureCandidateSource.BLOCK, "block-clear", geometry=source)
    builder = InfrastructureCandidateGeometryBuilder()
    original = builder.build(_result((candidate,)), infrastructure_type=_type())
    assert builder.build(
        _result((candidate,)), infrastructure_type=_type(),
        occupied=STRtree([box(0, 0, 5, 5)]),
    ) == original


def test_school_layout_fits_rotated_site_and_rejects_narrow_site() -> None:
    candidates = _result((
        _candidate(InfrastructureCandidateSource.BLOCK, "wide",
                   geometry=rotate(box(0, 0, 60, 50), 33)),
        _candidate(InfrastructureCandidateSource.BLOCK, "narrow",
                   geometry=box(100, 0, 110, 250)),
    ))
    builder = InfrastructureCandidateGeometryBuilder()
    result = builder.build(candidates, infrastructure_type=_type(), design_school_buildings=True)
    assert len(result.candidates) == 1
    school = result.candidates[0]
    assert school.source_id == "wide"
    assert school.school_building is not None and school.site_geometry is not None
    assert school.school_building.area == pytest.approx(648)
    assert school.site_geometry.buffer(-3, join_style="mitre").covers(school.school_building)
    assert result == builder.build(
        candidates, infrastructure_type=_type(), design_school_buildings=True,
    )
    legacy = builder.build(candidates, infrastructure_type=_type())
    assert len(legacy.candidates) == 2
    assert all(item.school_building is None for item in legacy.candidates)


def test_campus_layout_fits_capacity_and_preserves_open_space() -> None:
    candidates = _result((
        _candidate(InfrastructureCandidateSource.BLOCK, "wide",
                   geometry=rotate(box(0, 0, 80, 65), 27)),
        _candidate(InfrastructureCandidateSource.BLOCK, "triangle",
                   geometry=Polygon(((100, 0), (200, 0), (150, 100)))),
        _candidate(InfrastructureCandidateSource.BLOCK, "narrow",
                   geometry=box(300, 0, 320, 250)),
    ))
    policy = replace(_type(target_site_area_m2=5000), capacity=200,
                     minimum_site_area_m2=2500)
    builder = InfrastructureCandidateGeometryBuilder()
    result = builder.build(
        candidates, infrastructure_type=policy,
        design_school_buildings=True, school_campus_layout=True,
    )
    assert len(result.candidates) == 1
    school = result.candidates[0]
    assert school.source_id == "wide"
    assert school.school_building is not None and school.site_geometry is not None
    assert school.site_area_m2 is not None
    assert 800 <= school.school_building.area <= 0.45 * school.site_area_m2
    assert school.school_building.area < school.school_building.minimum_rotated_rectangle.area
    assert school.school_building.area > 648
    assert school.site_geometry.buffer(-3, join_style="mitre").covers(school.school_building)
    assert school.school_layout_version == "conceptual-campus-v2"
    assert builder.build(
        candidates, infrastructure_type=policy,
        design_school_buildings=True, school_campus_layout=True,
    ) == result


def test_campus_layout_never_accepts_occupied_or_undersized_sites() -> None:
    candidates = _result((
        _candidate(InfrastructureCandidateSource.BLOCK, "occupied",
                   geometry=box(0, 0, 80, 65)),
        _candidate(InfrastructureCandidateSource.BLOCK, "small",
                   geometry=box(100, 0, 145, 50)),
    ))
    policy = replace(_type(target_site_area_m2=5000), capacity=200,
                     minimum_site_area_m2=2500)
    result = InfrastructureCandidateGeometryBuilder().build(
        candidates, infrastructure_type=policy,
        occupied=STRtree([box(0, 0, 80, 65)]),
        design_school_buildings=True, school_campus_layout=True,
    )
    assert not result.candidates
