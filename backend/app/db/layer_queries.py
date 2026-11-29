"""Shared scoped reads for generated map layers."""

import uuid

from sqlalchemy import select
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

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
