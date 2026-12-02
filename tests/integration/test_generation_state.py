from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from geoalchemy2.elements import WKTElement
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.adapters import (
    LocalArtifactStore,
    SqlAlchemyGenerationRuntimeFactory,
)
from backend.app.application.generation import (
    GenerationClaimDisposition,
    GenerationExecutionError,
    StageCompletionInput,
    StageInvocation,
)
from backend.app.db.generation_state import SqlAlchemyGenerationStateStore
from backend.app.db.session import engine
from backend.app.models.generation_run import GenerationRun
from backend.app.models.job import Job
from backend.app.models.project import Project
from backend.app.models.run_stage_result import RunStageResult
from core.urban_generator.domain import (
    ConfigRef,
    PipelineContext,
    ResolvedConfigBinding,
    RunContext,
    StageResult,
    TerritorySnapshot,
    build_stage_fingerprint,
)
from core.urban_generator.domain.errors import CancelledError, PermanentError
from core.urban_generator.stages import StageRegistry, StageSkipReason
from core.urban_generator.stages.registry import StageAny
from worker.main import recover_interrupted

WORKING_SRID = 32637
SessionFactory: Callable[[], Session] = sessionmaker(
    bind=engine, autoflush=False, expire_on_commit=False
)


class DummyStage:
    name = "root"
    version = "1"
    dependencies: tuple[str, ...] = ()

    def validate_input(self, value: object) -> object:
        return value

    def execute(
        self,
        *,
        snapshot: TerritorySnapshot,
        context: RunContext,
        stage_input: object,
        config: object,
    ) -> StageResult[object]:
        raise NotImplementedError


@pytest.fixture(scope="module", autouse=True)
def migrated_database() -> None:
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture(autouse=True)
def clean_database(migrated_database: None) -> None:
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE projects, artifacts CASCADE"))
    yield
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE projects, artifacts CASCADE"))


def _setup(*, commit_sha: str | None = "a" * 40) -> tuple[uuid.UUID, uuid.UUID]:
    with SessionFactory() as session:
        project = Project(
            name="Generation state integration",
            working_srid=WORKING_SRID,
            boundary_metadata={},
            boundary=WKTElement(
                "MULTIPOLYGON(((0 0, 10 0, 10 10, 0 10, 0 0)))",
                srid=WORKING_SRID,
            ),
        )
        session.add(project)
        session.flush()
        run = GenerationRun(
            project_id=project.id,
            mode="EXPANSION",
            status="queued",
            seed=17,
            working_srid=WORKING_SRID,
            config_json={"scenario": "fixture"},
            config_schema_version="test-v1",
            commit_sha=commit_sha,
        )
        session.add(run)
        session.flush()
        job = Job(
            project_id=project.id,
            run_id=run.id,
            job_type="generation_run",
            idempotency_key=f"run:{run.id}",
            status="queued",
            attempt_count=0,
            max_attempts=3,
        )
        session.add(job)
        session.commit()
        return run.id, job.id


def _identity(
    store: SqlAlchemyGenerationStateStore,
    run_id: uuid.UUID,
):
    return store.resolve_identity(
        run_id=run_id,
        stage=DummyStage(),
        invocation=StageInvocation(
            stage_input=1,
            input_parts=("fixture:input:v1",),
            config_parts=("fixture:config:v1",),
        ),
    )


def _rows(run_id: uuid.UUID, job_id: uuid.UUID):
    with SessionFactory() as session:
        run = session.get(GenerationRun, run_id)
        job = session.get(Job, job_id)
        stage = session.query(RunStageResult).filter_by(
            run_id=run_id, stage_name="root"
        ).one_or_none()
        assert run is not None and job is not None
        session.expunge(run)
        session.expunge(job)
        if stage is not None:
            session.expunge(stage)
        return run, job, stage


def test_progress_is_committed_stage_by_stage_before_run_success() -> None:
    run_id, job_id = _setup()
    store = SqlAlchemyGenerationStateStore(session_factory=SessionFactory)
    assert store.claim(run_id=run_id) is GenerationClaimDisposition.STARTED

    run, job, stage = _rows(run_id, job_id)
    assert (run.status, job.status, job.attempt_count) == ("running", "running", 1)
    assert stage is None

    identity = _identity(store, run_id)
    store.start_stage(run_id=run_id, identity=identity)
    _, _, stage = _rows(run_id, job_id)
    assert stage is not None
    assert (stage.status, stage.progress_percent) == ("running", 0)
    assert stage.input_hash == identity.input_hash
    assert stage.config_hash == identity.config_hash
    assert stage.output_fingerprint is None

    result = StageResult(
        output=2,
        fingerprint=build_stage_fingerprint("root", "result:v1"),
    )
    store.complete_stage(run_id=run_id, stage_name="root", result=result)
    run, job, stage = _rows(run_id, job_id)
    assert stage is not None
    assert (run.status, job.status, stage.status) == (
        "running", "running", "succeeded"
    )
    assert stage.progress_percent == 100
    assert stage.output_fingerprint == result.fingerprint.value

    store.complete_run(run_id=run_id, expected_stage_names=("root",))
    run, job, _ = _rows(run_id, job_id)
    assert run.status == job.status == "succeeded"
    assert run.finished_at is not None
    assert job.finished_at is not None
    assert store.claim(run_id=run_id) is GenerationClaimDisposition.ALREADY_SUCCEEDED


def test_failed_stage_and_run_are_persisted_without_false_success() -> None:
    run_id, job_id = _setup()
    store = SqlAlchemyGenerationStateStore(session_factory=SessionFactory)
    store.claim(run_id=run_id)
    store.start_stage(run_id=run_id, identity=_identity(store, run_id))
    store.fail_stage(run_id=run_id, stage_name="root")
    store.fail_run(
        run_id=run_id,
        stage_name="root",
        error=PermanentError("generation execution failed"),
    )

    run, job, stage = _rows(run_id, job_id)
    assert stage is not None and stage.status == "failed"
    assert stage.output_fingerprint is None
    assert run.status == job.status == "failed"
    assert run.error_json is not None
    assert run.error_json["details"]["stage_name"] == "root"
    assert job.error_class == "permanent"
    assert job.attempt_count == 1

    with pytest.raises(GenerationExecutionError, match="queued"):
        store.claim(run_id=run_id)


def test_skipped_stage_has_no_output_fingerprint_and_can_complete_run() -> None:
    run_id, job_id = _setup()
    store = SqlAlchemyGenerationStateStore(session_factory=SessionFactory)
    store.claim(run_id=run_id)
    store.skip_stage(
        run_id=run_id,
        stage=DummyStage(),
        reason=StageSkipReason.REQUESTED,
        blocked_by=(),
    )
    _, _, stage = _rows(run_id, job_id)
    assert stage is not None
    assert stage.status == "skipped"
    assert stage.output_fingerprint is None
    assert stage.progress_percent == 100
    assert stage.diagnostics_json[0]["message"] == "REQUESTED"

    store.complete_run(run_id=run_id, expected_stage_names=("root",))
    run, job, _ = _rows(run_id, job_id)
    assert run.status == job.status == "succeeded"


def test_generation_refuses_run_without_real_commit_provenance() -> None:
    run_id, job_id = _setup(commit_sha=None)
    store = SqlAlchemyGenerationStateStore(session_factory=SessionFactory)

    with pytest.raises(GenerationExecutionError, match="commit SHA"):
        store.claim(run_id=run_id)
    run, job, stage = _rows(run_id, job_id)
    assert run.status == job.status == "queued"
    assert job.attempt_count == 0
    assert stage is None


def test_generation_rejects_incomplete_stage_progress_on_finalize() -> None:
    run_id, job_id = _setup()
    store = SqlAlchemyGenerationStateStore(session_factory=SessionFactory)
    store.claim(run_id=run_id)
    store.start_stage(run_id=run_id, identity=_identity(store, run_id))

    with pytest.raises(GenerationExecutionError, match="incomplete stage results"):
        store.complete_run(run_id=run_id, expected_stage_names=("root",))
    run, job, stage = _rows(run_id, job_id)
    assert run.status == job.status == "running"
    assert stage is not None and stage.status == "running"


def test_checkpoint_metadata_hit_is_not_treated_as_typed_output_rehydration() -> None:
    run_id, _job_id = _setup()
    store = SqlAlchemyGenerationStateStore(session_factory=SessionFactory)
    store.claim(run_id=run_id)
    identity = _identity(store, run_id)
    store.start_stage(run_id=run_id, identity=identity)
    store.complete_stage(
        run_id=run_id,
        stage_name="root",
        result=StageResult(
            output=2,
            fingerprint=build_stage_fingerprint("root", "result:v1"),
        ),
    )

    with pytest.raises(GenerationExecutionError, match="typed output hydration"):
        _identity(store, run_id)



class FixtureConfigResolver:
    def resolve(
        self,
        *,
        config_json: Mapping[str, object],
        schema_version: str,
        source: ConfigRef,
    ) -> tuple[ResolvedConfigBinding, ...]:
        assert config_json["scenario"] == "fixture"
        assert schema_version == "test-v1"
        return (
            ResolvedConfigBinding(
                stage_name="root",
                source=source,
                value="fixture-config",
            ),
        )


class FixtureInputResolver:
    def resolve(
        self,
        *,
        stage: StageAny,
        context: PipelineContext,
        config: object,
        outputs: Mapping[str, object],
    ) -> StageInvocation:
        assert stage.name == "root"
        assert config == "fixture-config"
        assert context.snapshot.settings.working_srid == WORKING_SRID
        assert not outputs
        return StageInvocation(
            stage_input=1,
            input_parts=("fixture:input:v1",),
            config_parts=("fixture-config",),
        )


def test_runtime_factory_assembles_existing_persistence_to_core_contract(
    tmp_path: Path,
) -> None:
    run_id, _job_id = _setup()
    factory = SqlAlchemyGenerationRuntimeFactory(
        session_factory=SessionFactory,
        artifact_store=LocalArtifactStore(tmp_path / "artifacts"),
        config_resolver=FixtureConfigResolver(),
        registry=StageRegistry(stages=(DummyStage(),)),
        input_resolver=FixtureInputResolver(),
    )

    runtime = factory.create(run_id=run_id)

    assert runtime.context.run.run_id == run_id
    assert runtime.context.snapshot.snapshot_id == run_id
    assert runtime.context.configured_stage_names == ("root",)
    assert runtime.context.require_config("root", str) == "fixture-config"
    assert runtime.registry.names == ("root",)


def test_cancel_request_serializes_with_stage_completion_and_run_finalization() -> None:
    run_id, job_id = _setup()
    store = SqlAlchemyGenerationStateStore(session_factory=SessionFactory)
    store.claim(run_id=run_id)
    store.start_stage(run_id=run_id, identity=_identity(store, run_id))

    assert store.request_cancel(run_id=run_id)
    with pytest.raises(CancelledError, match="cancellation requested"):
        store.complete_stage(
            run_id=run_id,
            stage_name="root",
            result=StageResult(
                output=2,
                fingerprint=build_stage_fingerprint("root", "not-published"),
            ),
        )
    with pytest.raises(CancelledError, match="cancellation requested"):
        store.complete_run(run_id=run_id, expected_stage_names=("root",))

    store.cancel_stage(run_id=run_id, stage_name="root")
    store.cancel_run(run_id=run_id, stage_name="root")
    run, job, stage = _rows(run_id, job_id)
    assert stage is not None
    assert (run.status, job.status, stage.status) == (
        "cancelled", "cancelled", "cancelled"
    )
    assert stage.output_fingerprint is None
    assert job.cancel_requested_at is not None
    assert job.error_class == "cancelled"
    assert store.claim(run_id=run_id) is GenerationClaimDisposition.CANCELLED


def test_cancel_request_after_completed_stage_blocks_final_success() -> None:
    run_id, job_id = _setup()
    store = SqlAlchemyGenerationStateStore(session_factory=SessionFactory)
    store.claim(run_id=run_id)
    store.start_stage(run_id=run_id, identity=_identity(store, run_id))
    store.complete_stage(
        run_id=run_id,
        stage_name="root",
        result=StageResult(
            output=2,
            fingerprint=build_stage_fingerprint("root", "completed"),
        ),
    )
    assert store.request_cancel(run_id=run_id)
    with pytest.raises(CancelledError):
        store.complete_run(run_id=run_id, expected_stage_names=("root",))
    store.cancel_run(run_id=run_id, stage_name=None)

    run, job, stage = _rows(run_id, job_id)
    assert stage is not None and stage.status == "succeeded"
    assert stage.output_fingerprint is not None
    assert run.status == job.status == "cancelled"
    assert run.error_json is not None
    assert run.error_json["details"]["stage_name"] == "assembly"


def test_materializer_failure_rolls_back_db_side_effect_and_stage_status() -> None:
    class FailingMaterializer:
        def materialize(self, *, session, run_id, stage_name, result, completion):
            assert stage_name == "root"
            assert completion.stage_input == 1
            run = session.get(GenerationRun, run_id)
            run.metrics_json = {"partial": 123}
            session.flush()
            raise RuntimeError("injected publication failure")

    run_id, job_id = _setup()
    store = SqlAlchemyGenerationStateStore(
        session_factory=SessionFactory, materializer=FailingMaterializer(),
    )
    assert store.claim(run_id=run_id) is GenerationClaimDisposition.STARTED
    store.start_stage(run_id=run_id, identity=_identity(store, run_id))
    with pytest.raises(RuntimeError, match="injected publication"):
        store.complete_stage(
            run_id=run_id, stage_name="root",
            result=StageResult(output=2, fingerprint=build_stage_fingerprint("result")),
            completion=StageCompletionInput(stage_input=1, config="fixture"),
        )
    run, _, stage = _rows(run_id, job_id)
    assert "partial" not in (run.metrics_json or {})
    assert stage.status == "running"
    assert stage.output_fingerprint is None
    store.fail_stage(run_id=run_id, stage_name="root")
    store.fail_run(run_id=run_id, stage_name="root", error=PermanentError("publication failed"))
    assert _rows(run_id, job_id)[0].status == "failed"


def test_materializer_not_called_after_cancel_request() -> None:
    class ForbiddenMaterializer:
        def materialize(self, **kwargs):
            raise AssertionError("cancelled stage must not publish")

    run_id, job_id = _setup()
    store = SqlAlchemyGenerationStateStore(
        session_factory=SessionFactory, materializer=ForbiddenMaterializer(),
    )
    assert store.claim(run_id=run_id) is GenerationClaimDisposition.STARTED
    store.start_stage(run_id=run_id, identity=_identity(store, run_id))
    assert store.request_cancel(run_id=run_id)
    with pytest.raises(CancelledError):
        store.complete_stage(
            run_id=run_id, stage_name="root",
            result=StageResult(output=2, fingerprint=build_stage_fingerprint("result")),
            completion=StageCompletionInput(stage_input=1, config="fixture"),
        )
    assert _rows(run_id, job_id)[2].status == "running"


@pytest.mark.parametrize("cancelled", [False, True])
def test_interrupted_generation_is_not_replayed(cancelled: bool) -> None:
    run_id, job_id = _setup()
    store = SqlAlchemyGenerationStateStore(session_factory=SessionFactory)
    assert store.claim(run_id=run_id) is GenerationClaimDisposition.STARTED
    store.start_stage(run_id=run_id, identity=_identity(store, run_id))
    if cancelled:
        assert store.request_cancel(run_id=run_id)
    recover_interrupted()
    run, job, stage = _rows(run_id, job_id)
    status = "cancelled" if cancelled else "failed"
    assert run.status == job.status == status
    assert stage is not None and stage.status == status
    assert stage.output_fingerprint is None
    assert job.attempt_count == 1
    assert job.finished_at is not None
    assert run.error_json is not None and run.error_json["retryable"] is False
    # Recovery is idempotent and cannot turn a failed run into a new attempt.
    recover_interrupted()
    assert _rows(run_id, job_id)[1].attempt_count == 1
