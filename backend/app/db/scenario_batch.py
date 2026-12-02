"""Worker admission for historical scenario batch memberships."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.application.generation import GenerationRetryScheduled
from backend.app.models.generation_run import GenerationRun
from backend.app.models.scenario_batch import ScenarioBatch, ScenarioBatchRun

BATCH_CAPACITY_RETRY_SECONDS = 30


class ScenarioBatchError(ValueError):
    """The persisted batch cannot admit another child."""


def locked_batch_for_run(session: Session, *, run_id: uuid.UUID) -> ScenarioBatch | None:
    """Lock the parent *before* the generation row to serialize concurrent claims."""

    return session.scalar(
        select(ScenarioBatch)
        .join(ScenarioBatchRun, ScenarioBatchRun.batch_id == ScenarioBatch.id)
        .where(ScenarioBatchRun.run_id == run_id)
        .with_for_update(of=ScenarioBatch)
    )


def require_batch_capacity(session: Session, *, batch: ScenarioBatch) -> None:
    """Require a free persisted slot while caller holds the parent row lock."""

    if batch.status not in {"queued", "running"}:
        raise ScenarioBatchError("batch does not accept new running children")
    active = session.scalar(
        select(func.count())
        .select_from(ScenarioBatchRun)
        .join(GenerationRun, GenerationRun.id == ScenarioBatchRun.run_id)
        .where(
            ScenarioBatchRun.batch_id == batch.id,
            GenerationRun.status == "running",
        )
    )
    if active is None or active >= batch.concurrency_limit:
        raise GenerationRetryScheduled(BATCH_CAPACITY_RETRY_SECONDS)
