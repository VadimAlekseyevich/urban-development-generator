from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

DEFAULT_ZONING_LAYER_LIMIT = 1000
MAX_ZONING_LAYER_LIMIT = 5000


class ZoningProjectNotFoundError(LookupError):
    """Raised when a zoning query references an unknown project."""


@dataclass(frozen=True, slots=True)
class ZoningRunSummary:
    id: uuid.UUID
    project_id: uuid.UUID
    status: str
    mode: str
    seed: int
    working_srid: int
    zone_count: int
    created_at: datetime
    finished_at: datetime | None


class ZoningLayerQueryRepository(Protocol):
    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        ...

    def list_runs(self, *, project_id: uuid.UUID) -> list[ZoningRunSummary]:
        ...

class ZoningLayerQueryService:
    """Application boundary for run selection and generated-zone viewport reads."""

    def __init__(self, repository: ZoningLayerQueryRepository) -> None:
        self._repository = repository

    def list_runs(self, *, project_id: uuid.UUID) -> tuple[ZoningRunSummary, ...]:
        if not self._repository.project_exists(project_id=project_id):
            raise ZoningProjectNotFoundError(project_id)
        return tuple(self._repository.list_runs(project_id=project_id))
