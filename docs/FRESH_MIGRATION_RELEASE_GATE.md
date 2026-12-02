# S14-T13 — Migration-from-zero release integration gate

The `release-migration-from-zero` job is the authoritative CI integration
test lane. Unit, migration-transition, browser and production-like Compose
checks remain separate. The current product uses local artifact storage.

## Distinct independent CI lane

The `release-migration-from-zero` GitHub Actions job provisions a separate
PostgreSQL 16/PostGIS container and Redis container. It creates database
`urban_generator_release_gate` **from `template0`**; it does not use an
existing app DB, tests' seeded DB, restored DB or production credentials.
The first inspection confirms there are **no** application or Alembic tables.
The second inspection follows `alembic upgrade head` and proves:

- The DB revision is the sole head from the source-controlled Alembic graph.
- Every currently registered SQLAlchemy model table and column is present;
  source/generated, jobs/outbox, stage results, scenario, and both exports are
  separately protected as required release tables.
- The migrated schema has the expected basic CHECK/FK coverage, PostGIS
  functions, both named spatial indexes and the ready-source immutability
  trigger.
- The entire `tests/integration` suite executes against **this newly
  migrated database**. It includes actual upload→worker→ready PostGIS ingest,
  run/job/stage persistence and retry/cancel, idempotent outbox dispatch,
  source and generated layer reads, export pathways, geospatial constraints,
  historical batch admission and protected operational metrics.
- A final Alembic/schema inspection asserts integration tests did not drift
  the revision. Three small JSON reports are uploaded as
  `fresh-release-migration-evidence` for 14 days. No database dump,
  personal data or connection credentials are uploaded.

CI intentionally uses **one linear migration head** and no schema snapshots
from an existing environment. The CLI `scripts.fresh_migration_gate`
refuses non-disposable database names and asserts the connected database
matches `--expected-database`. Do **not** run it against production. The
integration suite is not a proof that the production generation runtime
generates complete non-synthetic scenarios; that remains a distinct delivery
acceptance condition.

## Reproduction

With local PostGIS 16 and Redis available, run in a disposable environment:

```sh
# Create an isolated DB from template0, then explicitly export DATABASE_URL
uv run python -m scripts.fresh_migration_gate \
  --phase empty --expected-database urban_generator_release_gate \
  --output /tmp/release-empty.json
uv run alembic upgrade head
uv run python -m scripts.fresh_migration_gate \
  --phase migrated --expected-database urban_generator_release_gate \
  --output /tmp/release-schema.json
uv run pytest tests/integration
uv run python -m scripts.fresh_migration_gate \
  --phase migrated --expected-database urban_generator_release_gate \
  --output /tmp/release-posttests.json
```

The script only inspects the configured DB and writes its small evidence
file; it does not create, destroy, truncate or change the DB.

## Historical context

The former S3/MinIO investigation is preserved in
[Git history](https://github.com/VadimAlekseyevich/urban-development-generator/blob/d36135e9c0881869e332fe1200e35e070dbe24b3/docs/FRESH_MIGRATION_RELEASE_GATE.md).
External S3 storage is no longer part of the local product or its CI gates.

## Remaining risks

- The integration suite runs once in the independent fresh-schema lane;
  unit checks run in the Python lane. This removes the former redundant
  mixed-suite run, so cross-suite ordering is no longer exercised by CI.
  Developers can still run the combined suite with `uv run pytest`.
- Schema CHECK/FK count thresholds are coarse drift alarms, not guarantees
  of full relational integrity. Existing constraint-specific unit/integration
  tests and migration guards remain authoritative.
- Failure to create/migrate the isolated DB or a failing integration test
  **blocks merging**; evidence is not a success record until all required
  CI jobs succeed on the exact PR head.
