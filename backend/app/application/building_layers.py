from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

DEFAULT_BUILDING_LAYER_LIMIT = 1500
MAX_BUILDING_LAYER_LIMIT = 5000


class BuildingLayerProjectNotFoundError(LookupError):
    """Raised when building runs are requested for an unknown project."""

    def __init__(self, project_id: uuid.UUID) -> None:
        self.project_id = project_id
        super().__init__(f"project {project_id} was not found")


@dataclass(frozen=True, slots=True)
class BuildingRunSummary:
    id: uuid.UUID
    project_id: uuid.UUID
    status: str
    mode: str
    seed: int
    working_srid: int
    generated_building_count: int
    created_at: datetime
    finished_at: datetime | None


class BuildingLayerQueryRepository(Protocol):
    """Read-only persistence port for generated-building map reads."""

    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        ...

    def list_runs(self, *, project_id: uuid.UUID) -> list[BuildingRunSummary]:
        ...

class BuildingLayerQueryService:
    """Validate generated-building map reads and keep spatial SQL in an adapter."""

    def __init__(self, repository: BuildingLayerQueryRepository) -> None:
        self._repository = repository

    def list_runs(
        self,
        *,
        project_id: uuid.UUID,
    ) -> tuple[BuildingRunSummary, ...]:
        if not self._repository.project_exists(project_id=project_id):
            raise BuildingLayerProjectNotFoundError(project_id)
        return tuple(self._repository.list_runs(project_id=project_id))
