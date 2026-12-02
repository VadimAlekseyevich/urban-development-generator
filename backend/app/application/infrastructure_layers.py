from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

type InfrastructureOrigin = Literal["existing", "generated"]


class InfrastructureLayerProjectNotFoundError(LookupError):
    def __init__(self, project_id: uuid.UUID) -> None:
        self.project_id = project_id
        super().__init__(f"project {project_id} was not found")


class InfrastructureLayerRunNotFoundError(LookupError):
    def __init__(self, project_id: uuid.UUID, run_id: uuid.UUID) -> None:
        self.project_id = project_id
        self.run_id = run_id
        super().__init__(
            f"infrastructure run {run_id} was not found in project {project_id}"
        )


class InfrastructureReadModelNotReadyError(LookupError):
    def __init__(self, project_id: uuid.UUID, run_id: uuid.UUID) -> None:
        self.project_id = project_id
        self.run_id = run_id
        super().__init__(
            f"infrastructure read model is not ready for run {run_id} "
            f"in project {project_id}"
        )


@dataclass(frozen=True, slots=True)
class InfrastructureRunSummary:
    id: uuid.UUID
    project_id: uuid.UUID
    status: str
    mode: str
    seed: int
    working_srid: int
    existing_facility_count: int
    generated_facility_count: int
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class InfrastructureRunContext:
    project_id: uuid.UUID
    run_id: uuid.UUID
    working_srid: int
    status: str


@dataclass(frozen=True, slots=True)
class InfrastructureAgeCoverageSummary:
    demographic_group: str
    population: float
    covered_population: float
    coverage_ratio: float


@dataclass(frozen=True, slots=True)
class InfrastructureRawMetricSummary:
    metric_id: str
    scalar_value: float | None
    age_coverage: tuple[InfrastructureAgeCoverageSummary, ...] = ()


@dataclass(frozen=True, slots=True)
class InfrastructureFacilityAccessibilitySummary:
    origin: InfrastructureOrigin
    infrastructure_type_code: str
    max_network_distance_m: float
    reachable_demand_count: int
    nearest_distance_m: float | None
    farthest_distance_m: float | None
    facility_id: str | None = None
    source_ref: str | None = None
    source_feature_id: str | None = None
    candidate_id: str | None = None
    acceptance_index: int | None = None
    capacity: float | None = None
    network_snapshot_id: str | None = None


@dataclass(frozen=True, slots=True)
class InfrastructureMetricsSummary:
    project_id: uuid.UUID
    run_id: uuid.UUID
    read_model_version: str
    scenario_version: str
    scenario_fingerprint: str
    raw_metrics: tuple[InfrastructureRawMetricSummary, ...]
    diagnostics: dict[str, int]
    facility_accessibility: tuple[
        InfrastructureFacilityAccessibilitySummary,
        ...,
    ]


class InfrastructureLayerQueryRepository(Protocol):
    """Read-only port for one run's persisted S10 presentation state."""

    def project_exists(self, *, project_id: uuid.UUID) -> bool: ...

    def list_runs(
        self,
        *,
        project_id: uuid.UUID,
    ) -> list[InfrastructureRunSummary]: ...

    def get_run_context(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> InfrastructureRunContext | None: ...

    def get_metrics(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> InfrastructureMetricsSummary | None: ...

class InfrastructureLayerQueryService:
    """Validate bounded infrastructure reads and keep PostGIS SQL in an adapter."""

    def __init__(self, repository: InfrastructureLayerQueryRepository) -> None:
        self._repository = repository

    def list_runs(
        self,
        *,
        project_id: uuid.UUID,
    ) -> tuple[InfrastructureRunSummary, ...]:
        if not self._repository.project_exists(project_id=project_id):
            raise InfrastructureLayerProjectNotFoundError(project_id)
        return tuple(self._repository.list_runs(project_id=project_id))

    def get_metrics(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> InfrastructureMetricsSummary:
        self._require_run(project_id=project_id, run_id=run_id)
        metrics = self._repository.get_metrics(
            project_id=project_id,
            run_id=run_id,
        )
        if metrics is None:
            raise InfrastructureReadModelNotReadyError(project_id, run_id)
        return metrics

    def _require_run(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> InfrastructureRunContext:
        context = self._repository.get_run_context(
            project_id=project_id,
            run_id=run_id,
        )
        if context is None:
            raise InfrastructureLayerRunNotFoundError(project_id, run_id)
        return context
