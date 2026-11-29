from __future__ import annotations

import pytest
from shapely.affinity import rotate
from shapely.geometry import LineString, Point, box

from core.urban_generator.buildings import (
    BarFootprintSpec,
    BarFrontageFootprintStrategy,
    BuildingEnvelopeResult,
    BuildingEnvelopeSourceKind,
    BuildingEnvelopeStatus,
    BuildingFootprintStrategy,
    BuildingOrientationAxis,
    BuildingOrientationError,
    BuildingOrientationPolicy,
    BuildingOrientationSource,
    BuildingOrientationStrategy,
    BuildingPlacementCandidate,
    BuildingPlacementCandidateKind,
    BuildingPlacementFrontage,
    RectangularPointFootprintSpec,
)
from core.urban_generator.buildings.orientation import block_cross_axis, block_layout_axis
from core.urban_generator.stages.buildings import _bar_axis, _candidate_footprint

WORKING_SRID = 3857


def _envelope(geometry=None) -> BuildingEnvelopeResult:
    resolved = geometry if geometry is not None else box(0, 0, 40, 20)
    return BuildingEnvelopeResult(
        source_id="parcel:test",
        source_kind=BuildingEnvelopeSourceKind.PARCEL,
        working_srid=WORKING_SRID,
        status=BuildingEnvelopeStatus.READY,
        candidate_geometry=resolved,
        constraint_reports=(),
    )


def _candidate(
    *,
    x: float = 20.0,
    y: float = 10.0,
    kind: BuildingPlacementCandidateKind = BuildingPlacementCandidateKind.GRID,
    frontage_road_id: str | None = None,
) -> BuildingPlacementCandidate:
    return BuildingPlacementCandidate(
        candidate_id="candidate:00000001",
        source_id="parcel:test",
        kind=kind,
        point=Point(x, y),
        frontage_road_id=frontage_road_id,
    )


def _axis(
    source: BuildingOrientationSource,
    source_ref: str,
    coordinates: tuple[tuple[float, float], tuple[float, float]],
) -> BuildingOrientationAxis:
    return BuildingOrientationAxis(
        source=source,
        source_ref=source_ref,
        geometry=LineString(coordinates),
        working_srid=WORKING_SRID,
    )


def test_frontage_candidate_prefers_matching_frontage_axis() -> None:
    strategy = BuildingOrientationStrategy(working_srid=WORKING_SRID)
    candidate = _candidate(
        kind=BuildingPlacementCandidateKind.FRONTAGE,
        frontage_road_id="road:front",
        y=0.0,
    )
    matching = _axis(
        BuildingOrientationSource.FRONTAGE,
        "road:front",
        ((0, 0), (40, 0)),
    )
    other = _axis(
        BuildingOrientationSource.FRONTAGE,
        "road:other",
        ((0, 20), (40, 20)),
    )
    road = _axis(
        BuildingOrientationSource.ROAD,
        "road:near",
        ((20, -10), (20, 30)),
    )

    result = strategy.orient(
        candidate,
        envelope=_envelope(),
        frontage_axes=(other, matching),
        road_axes=(road,),
    )

    assert result.source is BuildingOrientationSource.FRONTAGE
    assert result.source_ref == "road:front"
    assert result.angle_degrees == pytest.approx(0.0)
    assert result.distance_to_anchor_m == pytest.approx(0.0)


def test_grid_candidate_uses_nearest_road_axis_deterministically() -> None:
    strategy = BuildingOrientationStrategy(working_srid=WORKING_SRID)
    near = _axis(
        BuildingOrientationSource.ROAD,
        "road:near",
        ((0, 8), (40, 8)),
    )
    far = _axis(
        BuildingOrientationSource.ROAD,
        "road:far",
        ((0, 0), (40, 0)),
    )

    first = strategy.orient(
        _candidate(),
        envelope=_envelope(),
        road_axes=(far, near),
    )
    second = strategy.orient(
        _candidate(),
        envelope=_envelope(),
        road_axes=(near, far),
    )

    assert first == second
    assert first.source is BuildingOrientationSource.ROAD
    assert first.source_ref == "road:near"
    assert first.distance_to_anchor_m == pytest.approx(2.0)
    assert first.angle_degrees == pytest.approx(0.0)


def test_principal_axis_fallback_uses_longest_rotated_envelope_axis() -> None:
    strategy = BuildingOrientationStrategy(working_srid=WORKING_SRID)

    result = strategy.orient(
        _candidate(),
        envelope=_envelope(box(0, 0, 60, 20)),
    )

    assert result.source is BuildingOrientationSource.PRINCIPAL_AXIS
    assert result.source_ref == "parcel:test"
    assert result.angle_degrees == pytest.approx(0.0)
    assert result.axis.length == pytest.approx(60.0)
    assert result.axis.centroid.equals(Point(30, 10))


def test_axis_distance_policy_falls_back_to_principal_axis() -> None:
    strategy = BuildingOrientationStrategy(
        working_srid=WORKING_SRID,
        policy=BuildingOrientationPolicy(max_axis_distance_m=3.0),
    )
    road = _axis(
        BuildingOrientationSource.ROAD,
        "road:far",
        ((0, 0), (40, 0)),
    )

    result = strategy.orient(
        _candidate(y=10.0),
        envelope=_envelope(),
        road_axes=(road,),
    )

    assert result.source is BuildingOrientationSource.PRINCIPAL_AXIS


def test_orientation_normalizes_reverse_and_diagonal_angles() -> None:
    strategy = BuildingOrientationStrategy(working_srid=WORKING_SRID)
    reverse = _axis(
        BuildingOrientationSource.ROAD,
        "road:reverse",
        ((40, 10), (0, 10)),
    )
    diagonal = _axis(
        BuildingOrientationSource.ROAD,
        "road:diag",
        ((0, 0), (20, 20)),
    )

    reverse_result = strategy.orient(
        _candidate(),
        envelope=_envelope(),
        road_axes=(reverse,),
    )
    diagonal_result = strategy.orient(
        _candidate(x=10, y=10),
        envelope=_envelope(),
        road_axes=(diagonal,),
    )

    assert reverse_result.angle_degrees == pytest.approx(0.0)
    assert diagonal_result.angle_degrees == pytest.approx(45.0)


def test_orientation_rejects_non_ready_mismatched_source_crs_and_axis_overflow() -> None:
    strategy = BuildingOrientationStrategy(
        working_srid=WORKING_SRID,
        max_axes=1,
    )
    blocked = BuildingEnvelopeResult(
        source_id="parcel:test",
        source_kind=BuildingEnvelopeSourceKind.PARCEL,
        working_srid=WORKING_SRID,
        status=BuildingEnvelopeStatus.BELOW_MINIMUM_AREA,
        candidate_geometry=box(0, 0, 10, 10),
        constraint_reports=(),
    )

    with pytest.raises(BuildingOrientationError, match="READY"):
        strategy.orient(_candidate(), envelope=blocked)

    other_candidate = BuildingPlacementCandidate(
        candidate_id="candidate:other",
        source_id="parcel:other",
        kind=BuildingPlacementCandidateKind.GRID,
        point=Point(5, 5),
    )
    with pytest.raises(BuildingOrientationError, match="source_id"):
        strategy.orient(other_candidate, envelope=_envelope())

    wrong_crs = BuildingOrientationAxis(
        source=BuildingOrientationSource.ROAD,
        source_ref="road:wrong",
        geometry=LineString(((0, 0), (10, 0))),
        working_srid=32637,
    )
    with pytest.raises(BuildingOrientationError, match="working_srid"):
        strategy.orient(
            _candidate(),
            envelope=_envelope(),
            road_axes=(wrong_crs,),
        )

    axes = (
        _axis(
            BuildingOrientationSource.ROAD,
            "road:1",
            ((0, 0), (10, 0)),
        ),
        _axis(
            BuildingOrientationSource.ROAD,
            "road:2",
            ((0, 1), (10, 1)),
        ),
    )
    with pytest.raises(BuildingOrientationError, match="axis limit exceeded"):
        strategy.orient(
            _candidate(),
            envelope=_envelope(),
            road_axes=axes,
        )


def test_orientation_policy_and_axis_contract_validate_metric_inputs() -> None:
    with pytest.raises(BuildingOrientationError, match="finite non-negative"):
        BuildingOrientationPolicy(max_axis_distance_m=-1.0)
    with pytest.raises(BuildingOrientationError, match="positive integer"):
        BuildingOrientationStrategy(
            working_srid=WORKING_SRID,
            max_axes=0,
        )
    with pytest.raises(ValueError, match="not projected"):
        BuildingOrientationStrategy(working_srid=4326)


def test_shared_block_axis_uses_longest_straight_frontage_and_is_deterministic() -> None:
    frontages = (
        BuildingPlacementFrontage("road:short", LineString(((0, 0), (0, 10)))),
        BuildingPlacementFrontage("road:main", LineString(((0, 0), (30, 30), (30, 35)))),
    )
    kwargs = dict(block_id="block:test", working_srid=WORKING_SRID)
    axis = block_layout_axis(box(0, 0, 100, 50), frontages=frontages, **kwargs)
    assert axis.source_ref == "road:main"
    assert axis.angle_degrees == pytest.approx(45)
    assert axis == block_layout_axis(
        box(0, 0, 100, 50), frontages=tuple(reversed(frontages)), **kwargs,
    )
    strategy = BuildingOrientationStrategy(working_srid=WORKING_SRID)
    for x, y in ((10, 5), (30, 15)):
        result = strategy.orient(_candidate(x=x, y=y), envelope=_envelope(), layout_axis=axis)
        assert result.angle_degrees == pytest.approx(45)
        assert result.source is BuildingOrientationSource.ROAD
    fallback = block_layout_axis(box(0, 0, 100, 50), frontages=(), **kwargs)
    assert fallback.source is BuildingOrientationSource.PRINCIPAL_AXIS
    assert fallback.angle_degrees == pytest.approx(0)


def test_cross_axis_fits_long_bar_on_deep_narrow_parcel() -> None:
    envelope = _envelope(box(0, 0, 10, 30))
    candidate = _candidate(x=5, y=15)
    parallel = _axis(BuildingOrientationSource.ROAD, "road:front", ((0, 0), (40, 0)))
    cross = block_cross_axis(parallel, block_id="block:test", origin=(5, 15))
    assert cross.source is BuildingOrientationSource.BLOCK_CROSS_AXIS
    assert cross.source_ref == "block:test"
    assert cross.angle_degrees == pytest.approx(90)
    assert cross == block_cross_axis(parallel, block_id="block:test", origin=(5, 15))
    orient = BuildingOrientationStrategy(working_srid=WORKING_SRID)
    strategy = BarFrontageFootprintStrategy(working_srid=WORKING_SRID)
    spec = BarFootprintSpec(length_m=24, depth_m=8)

    def footprint(axis: BuildingOrientationAxis):
        direction = orient.orient(candidate, envelope=envelope, layout_axis=axis)
        return strategy.create(
            candidate, envelope=envelope, spec=spec,
            axis=_bar_axis(
                candidate=candidate, orientation=direction, spec=spec,
                working_srid=WORKING_SRID,
            ),
        )

    assert footprint(parallel).footprint_geometry is None
    result = footprint(cross).footprint_geometry
    assert result is not None
    assert result.area == pytest.approx(192)
    assert envelope.candidate_geometry.covers(result)


def test_rectangular_fit_uses_final_rotated_geometry_not_intermediate_box() -> None:
    geometry = rotate(box(-13, -5, 13, 5), 45, origin=(0, 0))
    envelope = _envelope(geometry)
    candidate = _candidate(x=0, y=0)
    direction = BuildingOrientationStrategy(working_srid=WORKING_SRID).orient(
        candidate, envelope=envelope,
    )
    spec = RectangularPointFootprintSpec.rectangle(width_m=24, depth_m=8)
    assert not geometry.covers(box(-12, -4, 12, 4))
    result = _candidate_footprint(
        candidate=candidate, envelope=envelope, orientation=direction,
        strategy=BuildingFootprintStrategy.RECTANGULAR_POINT,
        working_srid=WORKING_SRID, spec=spec,
    )
    assert result is not None and geometry.covers(result)
    assert result.area == pytest.approx(192)
    assert _candidate_footprint(
        candidate=candidate, envelope=envelope, orientation=direction,
        strategy=BuildingFootprintStrategy.RECTANGULAR_POINT, working_srid=WORKING_SRID,
        spec=RectangularPointFootprintSpec.rectangle(width_m=30, depth_m=8),
    ) is None


def test_shared_block_axis_is_invariant_to_straight_frontage_segmentation() -> None:
    geometry = box(500000, 6000000, 500060, 6000020)
    main = "road:main"
    side = BuildingPlacementFrontage(
        "road:side", LineString(((500000, 6000000), (500000, 6000020))),
    )
    continuous = BuildingPlacementFrontage(
        main, LineString(((500000, 6000000), (500060, 6000000))),
    )
    split = (
        BuildingPlacementFrontage(
            main, LineString(((500030, 6000000), (500020, 6000000),
                              (500010, 6000000), (500000, 6000000))),
        ),
        BuildingPlacementFrontage(
            main, LineString(((500030, 6000000), (500040, 6000000),
                              (500050, 6000000), (500060, 6000000))),
        ),
    )
    kwargs = dict(block_id="block:test", working_srid=WORKING_SRID)
    expected = block_layout_axis(geometry, frontages=(side, continuous), **kwargs)
    assert expected.source_ref == main
    assert expected.geometry.length == pytest.approx(60)
    assert expected.angle_degrees == pytest.approx(0)
    assert block_layout_axis(geometry, frontages=(*split, side), **kwargs) == expected
    assert block_layout_axis(geometry, frontages=(side, *reversed(split)), **kwargs) == expected


def test_shared_block_axis_does_not_join_gaps_or_turns_into_straight_chords() -> None:
    frontages = (
        BuildingPlacementFrontage(
            "road:bent", LineString(((0, 0), (15, 0), (15, 15))),
        ),
        BuildingPlacementFrontage("road:gap", LineString(((0, 20), (10, 20)))),
        BuildingPlacementFrontage("road:gap", LineString(((20, 20), (30, 20)))),
        BuildingPlacementFrontage("road:straight", LineString(((0, 30), (20, 30)))),
    )
    axis = block_layout_axis(
        box(0, 0, 40, 40), block_id="block:test",
        working_srid=WORKING_SRID, frontages=frontages,
    )
    assert axis.source_ref == "road:straight"
    assert axis.geometry.length == pytest.approx(20)
