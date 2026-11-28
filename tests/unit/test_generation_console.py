import json
import uuid

from scripts.generation_console import (
    REPORT_BEGIN,
    REPORT_END,
    format_report,
    report_pending,
    road_config_summary,
    validation_summary,
)


def test_report_preserves_metrics_and_unicode_in_copyable_json() -> None:
    report = {"metrics": {"raw_scalars": {"values": {"a": 0, "b": None}}}, "name": "Рязань"}
    lines = format_report(report).splitlines()
    assert lines[0] == REPORT_BEGIN
    assert lines[-1] == REPORT_END
    assert json.loads("\n".join(lines[1:-1])) == report


def test_monitor_reports_latest_then_each_new_completion_only_once() -> None:
    old, latest, first, second = (uuid.uuid4() for _ in range(4))
    emitted: list[str] = []

    def load(run_id: uuid.UUID) -> dict[str, str]:
        return {"run_id": str(run_id)}

    seen = report_pending([old, latest], None, load=load, emit=emitted.append)
    assert len(emitted) == 1 and str(latest) in emitted[0]
    seen = report_pending([old, latest, first, second], seen, load=load, emit=emitted.append)
    report_pending([old, latest, first, second], seen, load=load, emit=emitted.append)
    assert len(emitted) == 3
    assert str(first) in emitted[1] and str(second) in emitted[2]


def test_missing_report_can_be_retried_and_empty_start_is_supported() -> None:
    run_id = uuid.uuid4()
    emitted: list[str] = []
    seen = report_pending([], None, emit=emitted.append)
    seen = report_pending([run_id], seen, load=lambda _: None, emit=emitted.append)
    assert not seen and not emitted
    seen = report_pending(
        [run_id], seen, load=lambda _: {"status": "failed"}, emit=emitted.append,
    )
    assert run_id in seen and '"failed"' in emitted[0]


def test_validation_summary_distinguishes_missing_and_passed_and_counts_all_failures() -> None:
    assert validation_summary(None) is None
    assert validation_summary({"results": []})["violation_count"] == 0
    failure = {"passed": False, "severity": "HARD", "code": "test", "problem_geometry": "big"}
    result = validation_summary({"results": [failure] * 11 + [{"passed": True}]})
    assert result["check_count"] == 12
    assert result["violations_by_severity"] == {"HARD": 11}
    assert result["examples_truncated"] is True
    assert len(result["violation_examples"]) == 10
    assert "problem_geometry" not in result["violation_examples"][0]


def test_road_config_summary_preserves_saved_flags_and_missing_values() -> None:
    config = {"stages": {"roads": {"config": {
        "straighten_routes_before_noding": True,
        "screen_existing_street_access": False,
        "fixed_attachment_policy": {"prefer_street_extensions": True},
        "growth_policy": {"use_existing_network_utility": False},
    }}}}
    assert road_config_summary(config) == {
        "straighten_routes_before_noding": True,
        "reuse_existing_street_corridors": None,
        "screen_existing_street_access": False,
        "prefer_street_extensions": True,
        "prefer_aligned_component_gaps": None,
        "use_existing_network_utility": False,
    }
    assert road_config_summary({}) is None
    assert road_config_summary(None) is None
