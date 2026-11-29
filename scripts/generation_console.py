"""Read-only console monitor of persisted generation results for local Compose."""

from __future__ import annotations

import argparse
import json
import time
import uuid
from collections import Counter
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from backend.app.db.session import SessionLocal
from backend.app.models import (
    GeneratedBlock,
    GeneratedBuilding,
    GeneratedInfrastructure,
    GeneratedParcel,
    GeneratedRoad,
    GeneratedZone,
    GenerationRun,
    RunStageResult,
)

TERMINAL = ("succeeded", "failed", "cancelled")
REPORT_BEGIN = "===== GENERATION REPORT BEGIN ====="
REPORT_END = "===== GENERATION REPORT END ====="


def terminal_run_ids() -> list[uuid.UUID]:
    """Only scan lightweight identities; report payloads are loaded once per run."""
    with SessionLocal() as session:
        return list(session.scalars(
            select(GenerationRun.id)
            .where(GenerationRun.status.in_(TERMINAL))
            .order_by(
                GenerationRun.finished_at.asc().nulls_first(),
                GenerationRun.created_at,
                GenerationRun.id,
            )
        ))


def validation_summary(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if payload is None or not isinstance(payload.get("results"), list):
        return None
    rows = payload["results"]
    failures = [row for row in rows if row["passed"] is False]
    return {
        "check_count": len(rows),
        "violation_count": len(failures),
        "violations_by_severity": dict(Counter(row["severity"] for row in failures)),
        "violations_by_code": dict(Counter(row["code"] for row in failures)),
        "violation_examples": [
            {key: value for key, value in row.items() if key != "problem_geometry"}
            for row in failures[:10]
        ],
        "examples_truncated": len(failures) > 10,
    }


def road_config_summary(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """Expose saved road switches without inferring them from the UI or revision."""
    if not isinstance(config, dict):
        return None
    stages = config.get("stages")
    if not isinstance(stages, dict):
        return None
    stage = stages.get("roads")
    if not isinstance(stage, dict) or not isinstance(stage.get("config"), dict):
        return None
    roads = stage["config"]
    attachment = roads.get("fixed_attachment_policy")
    growth = roads.get("growth_policy")
    return {
        "straighten_routes_before_noding": roads.get("straighten_routes_before_noding"),
        "reuse_existing_street_corridors": roads.get("reuse_existing_street_corridors"),
        "screen_existing_street_access": roads.get("screen_existing_street_access"),
        "prefer_street_extensions": (
            attachment.get("prefer_street_extensions") if isinstance(attachment, dict) else None
        ),
        "prefer_aligned_component_gaps": (
            attachment.get("prefer_aligned_component_gaps")
            if isinstance(attachment, dict) else None
        ),
        "use_existing_network_utility": (
            growth.get("use_existing_network_utility") if isinstance(growth, dict) else None
        ),
    }


def read_report(run_id: uuid.UUID) -> dict[str, Any] | None:
    """Use committed DB values, never execute algorithms or fetch geometry."""
    with SessionLocal() as session:
        run = session.get(GenerationRun, run_id)
        if run is None or run.status not in TERMINAL:
            return None
        stages = list(session.scalars(
            select(RunStageResult)
            .where(RunStageResult.run_id == run_id)
            .order_by(RunStageResult.started_at.asc().nulls_last(), RunStageResult.stage_name)
        ))
        counts = {}
        for name, model in (
            ("zones", GeneratedZone), ("road_edges", GeneratedRoad),
            ("blocks", GeneratedBlock), ("parcels", GeneratedParcel),
            ("buildings", GeneratedBuilding), ("facilities", GeneratedInfrastructure),
        ):
            counts[name] = session.scalar(
                select(func.count()).select_from(model).where(model.run_id == run_id)
            )
        building_types = [
            {"archetype": archetype, "floors": floors, "count": count}
            for archetype, floors, count in session.execute(
                select(GeneratedBuilding.archetype, GeneratedBuilding.floors, func.count())
                .where(GeneratedBuilding.run_id == run_id)
                .group_by(GeneratedBuilding.archetype, GeneratedBuilding.floors)
                .order_by(GeneratedBuilding.archetype, GeneratedBuilding.floors)
            )
        ]
        facility_types = [
            {"type": code, "count": count}
            for code, count in session.execute(
                select(GeneratedInfrastructure.infrastructure_type_code, func.count())
                .where(GeneratedInfrastructure.run_id == run_id)
                .group_by(GeneratedInfrastructure.infrastructure_type_code)
                .order_by(GeneratedInfrastructure.infrastructure_type_code)
            )
        ]
        elapsed = (
            (run.finished_at - run.started_at).total_seconds()
            if run.finished_at is not None and run.started_at is not None
            else None
        )
        return {
            "report_version": 1,
            "run_id": str(run.id),
            "project_id": str(run.project_id),
            "status": run.status,
            "partial_results": run.status != "succeeded",
            "mode": run.mode,
            "seed": run.seed,
            "working_srid": run.working_srid,
            "commit_sha": run.commit_sha,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "elapsed_seconds": elapsed,
            "dataset_version_ids": [str(version.id) for version in run.dataset_versions],
            "road_config_summary": road_config_summary(run.config_json),
            "config": run.config_json,
            "counts": counts,
            "building_types": building_types,
            "facility_types": facility_types,
            "stages": [
                {
                    "name": stage.stage_name,
                    "status": stage.status,
                    "elapsed_seconds": (
                        (stage.finished_at - stage.started_at).total_seconds()
                        if stage.finished_at is not None and stage.started_at is not None
                        else None
                    ),
                    "diagnostics": stage.diagnostics_json,
                }
                for stage in stages
            ],
            "metrics": run.metrics_json,
            "validation": validation_summary(run.validation_json),
            "error": run.error_json,
        }


def format_report(report: dict[str, Any]) -> str:
    # One line per top-level field: compact enough to copy from Windows CMD,
    # ASCII-safe for its code page, and still valid JSON between the markers.
    lines = [
        "  " + json.dumps(key) + ": " + json.dumps(value, ensure_ascii=True, allow_nan=False)
        for key, value in report.items()
    ]
    return REPORT_BEGIN + "\n{\n" + ",\n".join(lines) + "\n}\n" + REPORT_END


def report_pending(
    ids: list[uuid.UUID],
    seen: set[uuid.UUID] | None,
    *,
    load: Callable[[uuid.UUID], dict[str, Any] | None] = read_report,
    emit: Callable[[str], None] = print,
) -> set[uuid.UUID]:
    """At startup show just the latest terminal run; then every unseen run."""
    if seen is None:
        seen = set(ids[:-1])
    for run_id in ids:
        if run_id in seen:
            continue
        report = load(run_id)
        if report is not None:
            emit(format_report(report))
            seen.add(run_id)
    return seen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="print latest result and exit")
    args = parser.parse_args()
    print("Generation diagnostics: automatic reports for completed runs.", flush=True)
    seen: set[uuid.UUID] | None = None
    read_failed = False
    try:
        while True:
            try:
                ids = terminal_run_ids()
                if seen is None and not ids:
                    print("No completed generation yet.", flush=True)
                # Initialize separately so a transient report read cannot lose
                # the set of historical runs that should not be reprinted.
                if seen is None:
                    seen = set(ids[:-1])
                seen = report_pending(ids, seen, emit=lambda value: print(value, flush=True))
                read_failed = False
                if args.once:
                    return 0
            except SQLAlchemyError as exc:
                if not read_failed:
                    print(f"Diagnostics DB read failed ({type(exc).__name__}); retrying.",
                          flush=True)
                    read_failed = True
                if args.once:
                    return 1
            time.sleep(3)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
