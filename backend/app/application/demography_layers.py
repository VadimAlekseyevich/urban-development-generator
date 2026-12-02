from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class DemographyLayerProjectNotFoundError(LookupError):
    def __init__(self, project_id: uuid.UUID) -> None:
        super().__init__(f"project {project_id} was not found")


class DemographyLayerRunNotFoundError(LookupError):
    def __init__(self, project_id: uuid.UUID, run_id: uuid.UUID) -> None:
        super().__init__(
            f"demography run {run_id} was not found in project {project_id}"
        )


@dataclass(frozen=True, slots=True)
class DemographyAgeGroupMetric:
    code: str
    min_age: int
    max_age: int | None
    residents: int
    share: float


@dataclass(frozen=True, slots=True)
class DemographyRunSummary:
    id: uuid.UUID
    project_id: uuid.UUID
    status: str
    mode: str
    seed: int
    working_srid: int
    block_count: int
    population: int
    population_density_per_km2: float
    jobs_estimate: float
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class DemographyRunContext:
    project_id: uuid.UUID
    run_id: uuid.UUID
    working_srid: int
    status: str


@dataclass(frozen=True, slots=True)
class DemographyMetricsSummary:
    project_id: uuid.UUID
    run_id: uuid.UUID
    scenario_version: str
    scenario_fingerprint: str
    employment_config_version: str
    employment_config_fingerprint: str
    block_count: int
    area_m2: float
    population: int
    population_density_per_km2: float
    jobs_estimate: float
    age_groups: tuple[DemographyAgeGroupMetric, ...]


class DemographyLayerQueryRepository(Protocol):
    def project_exists(self, *, project_id: uuid.UUID) -> bool: ...

    def list_runs(
        self,
        *,
        project_id: uuid.UUID,
    ) -> list[DemographyRunSummary]: ...

    def get_run_context(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> DemographyRunContext | None: ...

    def get_metrics(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> DemographyMetricsSummary | None: ...

class DemographyLayerQueryService:
    def __init__(self, repository: DemographyLayerQueryRepository) -> None:
        self._repository = repository

    def list_runs(
        self,
        *,
        project_id: uuid.UUID,
    ) -> tuple[DemographyRunSummary, ...]:
        if not self._repository.project_exists(project_id=project_id):
            raise DemographyLayerProjectNotFoundError(project_id)
        return tuple(self._repository.list_runs(project_id=project_id))

    def get_metrics(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> DemographyMetricsSummary:
        metrics = self._repository.get_metrics(
            project_id=project_id,
            run_id=run_id,
        )
        if metrics is None:
            raise DemographyLayerRunNotFoundError(project_id, run_id)
        return metrics
