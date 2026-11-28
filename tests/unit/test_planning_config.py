"""The planning preview creates typed config, never generation state."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app.adapters.stage_config_resolver import (
    COMPLETE_CONFIG_SCHEMA_VERSION,
    CanonicalStageConfigResolver,
)
from backend.app.application.planning_config import PlanningParameters, build_planning_config
from backend.app.main import app
from core.urban_generator.domain import ConfigRef
from core.urban_generator.stages import CANONICAL_STAGE_ORDER


@pytest.mark.parametrize("source", ["slope", "landuse"])
def test_profile_is_complete_and_deterministic(source: str) -> None:
    params = PlanningParameters.model_validate({"suitability_source": source})
    first = build_planning_config(params)
    assert first == build_planning_config(params)
    assert first["schema_version"] == COMPLETE_CONFIG_SCHEMA_VERSION
    bindings = CanonicalStageConfigResolver(
        schema_version=COMPLETE_CONFIG_SCHEMA_VERSION,
    ).resolve(
        config_json=first, schema_version=COMPLETE_CONFIG_SCHEMA_VERSION,
        source=ConfigRef(name="generation", ref="test-profile"),
    )
    assert tuple(binding.stage_name for binding in bindings) == CANONICAL_STAGE_ORDER
    suitability = first["stages"]["suitability"]["config"]
    assert suitability["suitability"]["factors"][0]["code"] == source
    assert (suitability["landuse_weights"] is None) == (source == "slope")


def test_parameters_map_to_existing_stage_contracts() -> None:
    config = build_planning_config(PlanningParameters(
        cell_size_m=20, residential_percent=50, mixed_percent=30,
        floors=6, coverage_ratio=0.3, zoning_seeds=20, road_anchors=32,
        target_population=3000, area_per_person_m2=35,
        max_block_area_m2=30000, clinic_distance_m=1200, clinic_capacity=2000,
    ))["stages"]
    assert config["prepare_snapshot"]["config"]["cell_size_m"] == 20
    assert config["zoning"]["config"]["seed_count"] == 20
    assert config["zoning"]["config"]["zoning"]["zones"][0]["target_share"] == 0.5
    assert config["roads"]["config"]["anchor_policy"]["max_candidates"] == 32
    assert config["roads"]["config"]["anchor_policy"]["spatially_balanced"] is True
    assert config["blocks_and_parcels"]["config"]["split_policy"]["max_area_m2"] == 30000
    building = config["buildings"]["config"]
    assert building["building"]["archetypes"][0]["placement_scope"] == "parcel_or_block"
    assert all(rule["min_floors"] == rule["max_floors"] == 6
               for rule in building["attributes"]["rules"])
    assert building["archetype_specs"][0]["planning_floor_area_multiplier"] == 6
    assert building["zone_targets"][0]["target_far"] == pytest.approx(1.8)
    population = config["demography"]["config"]["scenario"]
    assert population["population_target"]["value"] == 3000
    assert population["residential_area_per_person_m2"] == 35
    clinic = config["infrastructure"]["config"]["infrastructure_types"][0]
    assert clinic["capacity"] == 2000
    assert clinic["max_network_distance_m"] == 1200


@pytest.mark.parametrize("invalid", [
    {"residential_percent": 90},
    {"floors": True},
    {"floors": 0},
    {"coverage_ratio": float("nan")},
    {"road_anchors": 10000},
    {"suitability_source": "unsupported"},
    {"building_profile": "unsupported"},
    {"infrastructure_profile": "unsupported"},
    {"surprise": 1},
])
def test_bad_parameters_fail_closed(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        PlanningParameters.model_validate(invalid)


def test_preview_http_contract() -> None:
    client = TestClient(app)
    url = "/api/v1/generation/planning-config"
    good = client.post(url, json={"floors": 5})
    assert good.status_code == 200, good.text
    assert len(good.json()["stages"]) == 12
    assert good.json()["stages"]["buildings"]["config"]["attributes"]["rules"][0][
        "min_floors"
    ] == 5
    assert client.post(url, json={"residential_percent": 90}).status_code == 422
    assert client.post(url, json={"floors": "5"}).status_code == 422


def test_optional_profiles_use_existing_strategies_and_preserve_baseline() -> None:
    baseline = build_planning_config(PlanningParameters())
    assert baseline == build_planning_config(PlanningParameters(
        building_profile="point", infrastructure_profile="clinic",
    ))
    mixed = build_planning_config(PlanningParameters(
        building_profile="mixed", infrastructure_profile="clinic_school",
    ))
    stages = mixed["stages"]
    for name, stage in baseline["stages"].items():
        if name not in {"buildings", "infrastructure"}:
            assert stages[name] == stage
    buildings = stages["buildings"]["config"]
    assert {item["archetype"] for item in buildings["building"]["archetypes"]} == {
        "point", "bar",
    }
    bar = next(item for item in buildings["archetype_specs"] if item["archetype"] == "bar")
    assert bar["footprint_spec"]["length_m"] == 24
    assert bar["footprint_spec"]["depth_m"] == 12
    assert {(r["zone_class"], r["archetype"]) for r in buildings["attributes"]["rules"]} == {
        ("residential", "point"), ("mixed", "point"), ("public", "point"),
        ("residential", "bar"), ("mixed", "bar"),
    }
    infrastructure = stages["infrastructure"]["config"]
    school = next(
        t for t in infrastructure["infrastructure_types"] if t["code"] == "school.general"
    )
    assert school["category"] == "education"
    assert school["demand_model"]["demographic_group"] == "child"
    assert school["candidate_policy"]["sources"] == ["block", "parcel"]
    assert school["minimum_site_area_m2"] == 1500
    assert school["capacity"] == 200
    assert mixed == build_planning_config(PlanningParameters(
        building_profile="mixed", infrastructure_profile="clinic_school",
    ))


@pytest.mark.parametrize(("profile", "changed_stage"), [
    ({"building_profile": "mixed"}, "buildings"),
    ({"infrastructure_profile": "clinic_school"}, "infrastructure"),
])
def test_optional_profiles_change_only_the_selected_stage(
    profile: dict[str, str], changed_stage: str,
) -> None:
    baseline = build_planning_config(PlanningParameters())
    variant = build_planning_config(PlanningParameters.model_validate(profile))
    assert variant["schema_version"] == baseline["schema_version"]
    assert {
        name for name, stage in baseline["stages"].items()
        if stage != variant["stages"][name]
    } == {changed_stage}


def test_refined_road_profile_changes_only_road_geometry_policy() -> None:
    baseline = build_planning_config(PlanningParameters())
    refined = build_planning_config(PlanningParameters(road_geometry_profile="refined"))
    assert baseline["stages"]["roads"]["config"]["geometry_simplification_cell_fraction"] == 0
    assert refined["stages"]["roads"]["config"]["geometry_simplification_cell_fraction"] == 0.75
    assert {
        name for name in baseline["stages"]
        if baseline["stages"][name] != refined["stages"][name]
    } == {"roads"}


def test_straight_road_profile_preserves_previous_profiles() -> None:
    previous = build_planning_config(PlanningParameters(road_geometry_profile="refined"))
    straight = build_planning_config(PlanningParameters(road_geometry_profile="straight"))
    old = previous["stages"]["roads"]["config"]
    new = straight["stages"]["roads"]["config"]
    assert old["straighten_routes_before_noding"] is False
    assert new["straighten_routes_before_noding"] is True
    assert {key for key in old if old[key] != new[key]} == {"straighten_routes_before_noding"}
    assert {key for key in previous["stages"]
            if previous["stages"][key] != straight["stages"][key]} == {"roads"}


def test_balanced_road_profile_changes_only_growth_policy_relative_to_straight() -> None:
    straight = build_planning_config(PlanningParameters(road_geometry_profile="straight"))
    balanced = build_planning_config(PlanningParameters(road_geometry_profile="balanced"))
    old, new = (item["stages"]["roads"]["config"] for item in (straight, balanced))
    assert {key for key in old if old[key] != new[key]} == {"growth_policy"}
    assert new["growth_policy"]["max_anchor_degree"] == 4
    assert new["growth_policy"]["minimum_detour_ratio"] == 1.5
    assert {key for key in straight["stages"]
            if straight["stages"][key] != balanced["stages"][key]} == {"roads"}


def test_integrated_road_profile_only_adds_source_reuse_to_balanced() -> None:
    balanced = build_planning_config(PlanningParameters(road_geometry_profile="balanced"))
    integrated = build_planning_config(PlanningParameters(road_geometry_profile="integrated"))
    old, new = (item["stages"]["roads"]["config"] for item in (balanced, integrated))
    assert {key for key in old if old[key] != new[key]} == {"reuse_existing_street_corridors"}
    assert new["reuse_existing_street_corridors"] is True


def test_street_first_profile_only_adds_pre_routing_anchor_screen() -> None:
    integrated = build_planning_config(PlanningParameters(road_geometry_profile="integrated"))
    street_first = build_planning_config(PlanningParameters(road_geometry_profile="street_first"))
    old, new = (item["stages"]["roads"]["config"] for item in (integrated, street_first))
    assert {key for key in old if old[key] != new[key]} == {"screen_existing_street_access"}
    assert new["screen_existing_street_access"] is True
    assert {key for key in integrated["stages"]
            if integrated["stages"][key] != street_first["stages"][key]} == {"roads"}


def test_street_extend_profile_only_changes_attachment_policy() -> None:
    first = build_planning_config(PlanningParameters(road_geometry_profile="street_first"))
    extend = build_planning_config(PlanningParameters(road_geometry_profile="street_extend"))
    old, new = (item["stages"]["roads"]["config"] for item in (first, extend))
    assert {key for key in old if old[key] != new[key]} == {"fixed_attachment_policy"}
    assert new["fixed_attachment_policy"]["prefer_street_extensions"] is True
    assert old["fixed_attachment_policy"]["prefer_street_extensions"] is False
    assert {key for key in first["stages"]
            if first["stages"][key] != extend["stages"][key]} == {"roads"}


def test_street_gaps_profile_only_adds_component_gap_preference() -> None:
    extend = build_planning_config(PlanningParameters(road_geometry_profile="street_extend"))
    gaps = build_planning_config(PlanningParameters(road_geometry_profile="street_gaps"))
    old, new = (item["stages"]["roads"]["config"] for item in (extend, gaps))
    assert {key for key in old if old[key] != new[key]} == {"fixed_attachment_policy"}
    before, after = old["fixed_attachment_policy"], new["fixed_attachment_policy"]
    assert {key for key in before if before[key] != after[key]} == {
        "prefer_aligned_component_gaps",
    }
    assert after["prefer_aligned_component_gaps"] is True
    assert before["prefer_aligned_component_gaps"] is False
    assert {key for key in extend["stages"]
            if extend["stages"][key] != gaps["stages"][key]} == {"roads"}


def test_network_utility_is_opt_in_and_changes_only_growth_policy() -> None:
    control = build_planning_config(PlanningParameters(road_geometry_profile="street_gaps"))
    improved = build_planning_config(PlanningParameters(
        road_geometry_profile="street_gaps", road_network_utility=True,
    ))
    old, new = (item["stages"]["roads"]["config"] for item in (control, improved))
    assert {key for key in old if old[key] != new[key]} == {"growth_policy"}
    assert old["growth_policy"]["use_existing_network_utility"] is False
    assert new["growth_policy"]["use_existing_network_utility"] is True
    assert {key for key in control["stages"]
            if control["stages"][key] != improved["stages"][key]} == {"roads"}


def test_urban_profile_reuses_all_implemented_geometry_strategies() -> None:
    control = build_planning_config(PlanningParameters(building_profile="mixed"))
    urban = build_planning_config(PlanningParameters(building_profile="urban"))
    assert {key for key in control["stages"]
            if control["stages"][key] != urban["stages"][key]} == {"buildings", "infrastructure"}
    assert urban["stages"]["infrastructure"]["config"]["design_school_buildings"] is True
    buildings = urban["stages"]["buildings"]["config"]
    assert buildings["adaptive_archetype_selection"] is True
    assert buildings["compare_block_layouts"] is True
    assert buildings["coherent_block_grid"] is True
    assert control["stages"]["buildings"]["config"]["coherent_block_grid"] is False
    assert {item["archetype"] for item in buildings["building"]["archetypes"]} == {
        "point", "bar", "perimeter", "courtyard", "public",
    }
    bar = next(item for item in buildings["archetype_specs"] if item["archetype"] == "bar")
    assert bar["footprint_spec"]["length_m"] == 48
    assert [item["length_m"] for item in bar["alternative_footprint_specs"]] == [36, 24]
    for item in buildings["archetype_specs"]:
        if item["archetype"] in ("perimeter", "courtyard"):
            assert len(item["alternative_footprint_specs"]) == 3
            assert item["footprint_spec"]["require_usable_court"] is True
            assert all(spec["require_usable_court"] for spec in item["alternative_footprint_specs"])
    assert all(item["placement_scope"] == "block"
               for item in buildings["building"]["archetypes"]
               if item["archetype"] in ("perimeter", "courtyard"))


def test_school_reservation_enabled_only_in_current_school_scenario() -> None:
    for profile, infrastructure, expected in (
        ("urban", "clinic_school", True), ("urban", "clinic", False),
        ("mixed", "clinic_school", False),
    ):
        config = build_planning_config(PlanningParameters(
            building_profile=profile, infrastructure_profile=infrastructure,
        ))
        assert config["stages"]["buildings"]["config"]["reserve_school_sites"] is expected


def test_current_school_configuration_uses_larger_campus_not_legacy_sizes() -> None:
    for profile, minimum, target in (("urban", 2500, 5000), ("mixed", 1500, 3000)):
        config = build_planning_config(PlanningParameters(
            building_profile=profile, infrastructure_profile="clinic_school",
        ))["stages"]["infrastructure"]["config"]
        assert config["school_campus_layout"] is (profile == "urban")
        school = next(item for item in config["infrastructure_types"]
                      if item["code"] == "school.general")
        assert school["minimum_site_area_m2"] == minimum
        assert school["target_site_area_m2"] == target


def test_current_urban_profile_uses_larger_compact_building_variants() -> None:
    buildings = build_planning_config(PlanningParameters(
        building_profile="urban",
    ))["stages"]["buildings"]["config"]
    compact = next(item for item in buildings["archetype_specs"] if item["archetype"] == "point")
    assert compact["footprint_spec"]["width_m"] == 24
    assert compact["footprint_spec"]["depth_m"] == 20
    assert [(spec["width_m"], spec["depth_m"])
            for spec in compact["alternative_footprint_specs"]] == [(20, 16), (16, 16), (12, 12)]
