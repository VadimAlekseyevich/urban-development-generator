"""Shared transactional writes for generated spatial rows."""

import uuid
from typing import Any

from sqlalchemy import Table, delete, func, insert, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from backend.app.models.generation_run import GenerationRun
from core.urban_generator.domain import DataError


def lock_run_context(
    session: Session, run_id: uuid.UUID, error: type[DataError],
) -> tuple[str, int]:
    row = session.execute(
        select(GenerationRun.status, GenerationRun.working_srid)
        .where(GenerationRun.id == run_id)
        .with_for_update()
    ).one_or_none()
    if row is None:
        raise error(f"generation run not found: {run_id}")
    return str(row.status), int(row.working_srid)


def count_rows(
    session: Session, table: Table, *scope: ColumnElement[bool],
) -> int:
    return int(session.scalar(select(func.count()).select_from(table).where(*scope)) or 0)


def insert_rows(
    session: Session, table: Table, rows: list[dict[str, Any]], max_insert_rows: int,
) -> tuple[int, int]:
    statements = 0
    for start in range(0, len(rows), max_insert_rows):
        session.execute(insert(table), rows[start:start + max_insert_rows])
        statements += 1
    return len(rows), statements


def replace_rows(
    session: Session, table: Table, rows: list[dict[str, Any]], max_insert_rows: int,
    *scope: ColumnElement[bool],
) -> tuple[int, int, int]:
    deleted = count_rows(session, table, *scope)
    session.execute(delete(table).where(*scope))
    inserted, statements = insert_rows(session, table, rows, max_insert_rows)
    return deleted, inserted, statements
