from __future__ import annotations

import uuid
from typing import Any, cast

from sqlalchemy.orm import Session

from backend.app.application.metric_dashboard import (
    RUN_EVALUATION_METRICS_KEY,
    MetricDashboardRunRecord,
)
from backend.app.db.layer_queries import project_exists, run_summary_statement
from backend.app.models.generation_run import GenerationRun


class SqlAlchemyMetricDashboardQueryRepository:
    """Read run-scoped persisted evaluation envelopes for presentation."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        return project_exists(self._session, project_id)

    def list_metric_runs(
        self,
        *,
        project_id: uuid.UUID,
        limit: int,
    ) -> list[MetricDashboardRunRecord]:
        statement = (
            run_summary_statement(project_id, GenerationRun.metrics_json)
            .where(
                GenerationRun.metrics_json.is_not(None),
                GenerationRun.metrics_json.op("?")(
                    RUN_EVALUATION_METRICS_KEY
                ),
            )
            .limit(limit)
        )
        rows = self._session.execute(statement).mappings().all()
        return [_record(row) for row in rows]

    def get_run(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> MetricDashboardRunRecord | None:
        statement = run_summary_statement(project_id, GenerationRun.metrics_json).where(
            GenerationRun.id == run_id,
        )
        row = self._session.execute(statement).mappings().one_or_none()
        return _record(row) if row is not None else None


def _record(row: Any) -> MetricDashboardRunRecord:
    metrics_json = row["metrics_json"]
    if metrics_json is not None and not isinstance(metrics_json, dict):
        raise ValueError("persisted metrics_json must be an object or null")
    return MetricDashboardRunRecord(
        id=row["id"],
        project_id=row["project_id"],
        status=row["status"],
        mode=row["mode"],
        seed=row["seed"],
        working_srid=row["working_srid"],
        metrics_json=(
            cast(dict[str, Any], metrics_json)
            if metrics_json is not None
            else None
        ),
        created_at=row["created_at"],
        finished_at=row["finished_at"],
    )
