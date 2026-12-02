from __future__ import annotations

import uuid
from typing import Any, cast

from sqlalchemy.orm import Session

from backend.app.application.validation_layers import ValidationRunRecord
from backend.app.db.layer_queries import project_exists, run_summary_statement
from backend.app.models.generation_run import GenerationRun


class SqlAlchemyValidationLayerQueryRepository:
    """Read canonical validation payloads scoped to project/run identity."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        return project_exists(self._session, project_id)

    def list_validation_runs(
        self,
        *,
        project_id: uuid.UUID,
        limit: int,
    ) -> list[ValidationRunRecord]:
        statement = (
            run_summary_statement(project_id, GenerationRun.validation_json)
            .where(
                GenerationRun.validation_json.is_not(None),
            )
            .limit(limit)
        )
        rows = self._session.execute(statement).mappings().all()
        return [_record(row) for row in rows]

    def get_validation_run(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> ValidationRunRecord | None:
        statement = run_summary_statement(project_id, GenerationRun.validation_json).where(
            GenerationRun.id == run_id,
            GenerationRun.validation_json.is_not(None),
        )
        row = self._session.execute(statement).mappings().one_or_none()
        return _record(row) if row is not None else None


def _record(row: Any) -> ValidationRunRecord:
    validation = row["validation_json"]
    if not isinstance(validation, dict):
        raise ValueError("persisted validation_json must be an object")
    return ValidationRunRecord(
        id=row["id"],
        project_id=row["project_id"],
        status=row["status"],
        mode=row["mode"],
        seed=row["seed"],
        working_srid=row["working_srid"],
        validation_json=cast(dict[str, Any], validation),
        created_at=row["created_at"],
        finished_at=row["finished_at"],
    )
