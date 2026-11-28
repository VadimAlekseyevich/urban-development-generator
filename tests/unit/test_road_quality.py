import uuid

import pytest
from shapely.geometry import LineString

from core.urban_generator.domain import WorldStateContract
from core.urban_generator.roads import NodedRoad, RoadGraphBuilder, RoadGraphInput
from core.urban_generator.roads import road_quality
from core.urban_generator.roads.road_quality import measure_road_geometry
from core.urban_generator.roads.semantic_noding import SemanticRoad

_RUN_ID = uuid.UUID("12345678-1234-5678-1234-567812345678")


def _measure(*roads):
    inputs = tuple(
        RoadGraphInput(
            NodedRoad(road.road_id, (road.geometry,)),
            WorldStateContract.generated_for(_RUN_ID) if generated
            else WorldStateContract.fixed_source(),
        )
        for road, generated in roads
    )
    graph = RoadGraphBuilder(working_srid=32637).build(inputs)
    return measure_road_geometry(graph, {road.road_id: road for road, _ in roads})


def _road(key, coordinates, generated=False, **grade):
    return SemanticRoad(key, LineString(coordinates), **grade), generated


def test_parallel_lengths_are_unions_not_pairwise_sums():
    result = _measure(
        _road("source1", ((0, 0), (100, 0))),
        _road("source2", ((0, 4), (100, 4))),
        _road("new1", ((0, 5), (100, 5)), True),
        _road("new2", ((20, 8), (80, 8)), True),
    )
    assert result.generated_ground_length_m == 160
    assert result.near_parallel_source_m == pytest.approx(160)
    assert result.near_parallel_generated_m == pytest.approx(120)
    assert result.near_parallel_any_m == pytest.approx(160)
    assert result.exact_overlap_m == 0
    assert not result.proximity_limit_reached


def test_proximity_excludes_perpendicular_far_and_other_grade_roads():
    result = _measure(
        _road("new", ((0, 0), (100, 0)), True),
        _road("crossing", ((50, -20), (50, 20))),
        _road("far", ((0, 11), (100, 11))),
        _road("bridge", ((0, 1), (100, 1)), bridge=True, layer=1),
        _road("tunnel", ((0, 2), (100, 2)), tunnel=True),
    )
    assert result.near_parallel_any_m == 0
    assert result.exact_overlap_m == 0


def test_exact_overlap_counts_only_shared_generated_length():
    result = _measure(
        _road("source", ((20, 0), (80, 0))),
        _road("other", ((40, 0), (90, 0))),
        _road("new", ((0, 0), (100, 0)), True),
    )
    assert result.near_parallel_any_m == pytest.approx(70)
    assert result.exact_overlap_m == pytest.approx(70)


def test_junction_uses_outgoing_tangent_and_ignores_source_only_nodes():
    result = _measure(
        _road("west", ((-10, 0), (0, 0))),
        _road("east", ((0, 0), (10, 0))),
        _road("north", ((0, 0), (0, 10))),
        _road("south", ((0, 0), (0, -10))),
        _road("new", ((0, 0), (10, 1), (10, 50)), True),
        _road("fixed1", ((100, 0), (110, 0))),
        _road("fixed2", ((100, 0), (110, 1))),
        _road("fixed3", ((100, 0), (100, 10))),
    )
    assert result.generated_junction_count == 1
    assert result.acute_generated_junction_count == 1
    assert result.high_degree_generated_junction_count == 1


def test_right_angle_junction_is_not_acute():
    result = _measure(
        _road("west", ((-10, 0), (0, 0))),
        _road("east", ((0, 0), (10, 0))),
        _road("north", ((0, 0), (0, 10)), True),
    )
    assert result.generated_junction_count == 1
    assert result.acute_generated_junction_count == 0


def test_proximity_cap_reports_unavailable_not_zero(monkeypatch):
    monkeypatch.setattr(road_quality, "_MAX_SEGMENTS", 1)
    result = _measure(
        _road("source", ((0, 0), (100, 0))),
        _road("new", ((0, 1), (100, 1)), True),
    )
    assert result.generated_ground_length_m == 100
    assert result.proximity_limit_reached
    assert result.near_parallel_any_m is None
    assert result.exact_overlap_m is None
