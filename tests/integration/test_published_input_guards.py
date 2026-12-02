"""Database publication and immutability guards for saved experiments."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from backend.app.db.session import engine
from backend.app.models.dataset import Dataset, DatasetVersion
from backend.app.models.generation_run import GenerationRun
from backend.app.models.project import Project

PROJECT_CRS = 3857


@pytest.fixture(scope="module", autouse=True)
def migrated_database() -> None:
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture(autouse=True)
def clean_database(migrated_database: None) -> Iterator[None]:
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE projects, artifacts CASCADE"))
    yield
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE projects, artifacts CASCADE"))


def _fixture() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    with Session(engine, expire_on_commit=False) as session:
        with session.begin():
            project = Project(
                name="Publication project", working_srid=PROJECT_CRS, boundary_metadata={},
            )
            foreign = Project(
                name="Other publication project", working_srid=PROJECT_CRS,
                boundary_metadata={},
            )
            session.add_all([project, foreign])
            session.flush()
            dataset = Dataset(project_id=project.id, kind="osm")
            session.add(dataset)
            session.flush()
            a = DatasetVersion(
                dataset_id=dataset.id, version=1, status="processing",
                source_metadata={"format": "fixture"},
            )
            b = DatasetVersion(
                dataset_id=dataset.id, version=2, status="processing",
                source_metadata={"format": "fixture"},
            )
            run = GenerationRun(
                project_id=project.id, mode="EXPANSION", status="queued",
                seed=9, working_srid=PROJECT_CRS, config_json={},
                config_schema_version="1", commit_sha="a" * 40,
            )
            session.add_all([a, b, run])
            session.flush()
            run.dataset_versions.append(a)
            return project.id, foreign.id, a.id, b.id, run.id


def test_published_owner_inputs_are_guarded() -> None:
    project, foreign, version, _other_version, _run = _fixture()
    # A project without published version or successful run may still update
    # its working CRS; publication then seals that coordinate system.
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE projects SET working_srid = 32637 WHERE id = :project_id"),
            {"project_id": project},
        )
    with Session(engine) as session:
        with session.begin():
            item = session.get(DatasetVersion, version)
            assert item is not None
            item.status = "ready"

    # SQL migration guards also protect writes bypassing the ORM.
    for statement, parameters, message in (
        (
            "UPDATE dataset_versions SET status = 'processing' WHERE id = :version_id",
            {"version_id": version},
            "ready dataset version status is terminal",
        ),
        (
            "UPDATE projects SET working_srid = 3857 WHERE id = :project_id",
            {"project_id": project},
            "project working_srid is immutable",
        ),
        (
            "UPDATE datasets SET project_id = :foreign_id WHERE id = "
            "(SELECT dataset_id FROM dataset_versions WHERE id = :version_id)",
            {"foreign_id": foreign, "version_id": version},
            "published dataset versions cannot be moved",
        ),
    ):
        with pytest.raises(DBAPIError, match=message):
            with engine.begin() as conn:
                conn.execute(text(statement), parameters)


def test_source_row_write_blocks_concurrent_ready_transition() -> None:
    _project, _foreign, version, _other, _run = _fixture()
    with engine.connect() as first:
        with first.begin():
            first.execute(
                text(
                    "INSERT INTO source_facilities "
                    "(id, dataset_version_id, source_feature_id, facility_class, "
                    "attributes_json, geometry) "
                    "VALUES (:id, :version, 'pending', 'school', '{}'::jsonb, "
                    "ST_SetSRID(ST_MakePoint(0, 0), 3857))"
                ),
                {"id": uuid.uuid4(), "version": version},
            )
            # The inserted row's BEFORE trigger holds a SHARE lock on the
            # version until commit. Ready publication must wait for that
            # write, so publication cannot race the pending write.
            with engine.connect() as second:
                with pytest.raises(DBAPIError, match="lock timeout"):
                    with second.begin():
                        second.execute(text("SET LOCAL lock_timeout = '200ms'"))
                        second.execute(
                            text(
                                "UPDATE dataset_versions SET status = 'ready' "
                                "WHERE id = :version"
                            ),
                            {"version": version},
                        )
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE dataset_versions SET status = 'ready' "
                "WHERE id = :version"
            ),
            {"version": version},
        )
    with pytest.raises(DBAPIError, match="immutable"):
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO source_facilities "
                    "(id, dataset_version_id, source_feature_id, facility_class, "
                    "attributes_json, geometry) "
                    "VALUES (:id, :version, 'late', 'school', '{}'::jsonb, "
                    "ST_SetSRID(ST_MakePoint(0, 0), 3857))"
                ),
                {"id": uuid.uuid4(), "version": version},
            )


def test_generated_row_write_blocks_concurrent_success_transition() -> None:
    _project, _foreign, _version, _other, run = _fixture()
    with engine.connect() as first:
        with first.begin():
            first.execute(
                text(
                    "INSERT INTO generated_roads (id, run_id, attributes_json, geometry) "
                    "VALUES (:id, :run, '{}'::jsonb, "
                    "ST_GeomFromText('LINESTRING(0 0, 1 1)', 3857))"
                ),
                {"id": uuid.uuid4(), "run": run},
            )
            with engine.connect() as second:
                with pytest.raises(DBAPIError, match="lock timeout"):
                    with second.begin():
                        second.execute(text("SET LOCAL lock_timeout = '200ms'"))
                        second.execute(
                            text(
                                "UPDATE generation_runs SET status = 'succeeded' "
                                "WHERE id = :run"
                            ),
                            {"run": run},
                        )
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE generation_runs SET status = 'succeeded' "
                "WHERE id = :run"
            ),
            {"run": run},
        )
    with pytest.raises(DBAPIError, match="immutable"):
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO generated_roads (id, run_id, attributes_json, geometry) "
                    "VALUES (:id, :run, '{}'::jsonb, "
                    "ST_GeomFromText('LINESTRING(0 0, 1 1)', 3857))"
                ),
                {"id": uuid.uuid4(), "run": run},
            )
