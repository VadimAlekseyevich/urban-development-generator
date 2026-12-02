"""Shared scoped reads for generated map layers."""

import uuid
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement, SQLColumnExpression

from backend.app.models.generation_run import GenerationRun
from backend.app.models.project import Project


def project_exists(session: Session, project_id: uuid.UUID) -> bool:
    return session.scalar(select(Project.id).where(Project.id == project_id)) is not None


def run_context_row(
    session: Session, *, project_id: uuid.UUID, run_id: uuid.UUID,
) -> RowMapping | None:
    statement = select(
        GenerationRun.project_id,
        GenerationRun.id,
        GenerationRun.working_srid,
        GenerationRun.status,
    ).where(
        GenerationRun.id == run_id,
        GenerationRun.project_id == project_id,
    )
    return session.execute(statement).mappings().one_or_none()


def run_summary_statement(
    project_id: uuid.UUID, *extra: SQLColumnExpression[Any],
) -> Select[Any]:
    return (
        select(
            GenerationRun.id,
            GenerationRun.project_id,
            GenerationRun.status,
            GenerationRun.mode,
            GenerationRun.seed,
            GenerationRun.working_srid,
            GenerationRun.created_at,
            GenerationRun.finished_at,
            *extra,
        )
        .where(GenerationRun.project_id == project_id)
        .order_by(GenerationRun.created_at.desc(), GenerationRun.id.desc())
    )


def run_summary_rows(
    session: Session, project_id: uuid.UUID, *counts: ColumnElement[Any],
) -> list[RowMapping]:
    statement = run_summary_statement(project_id, *counts)
    return list(session.execute(statement).mappings().all())

