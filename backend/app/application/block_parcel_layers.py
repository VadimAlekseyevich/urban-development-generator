from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

DEFAULT_BLOCK_PARCEL_LAYER_LIMIT = 1000
MAX_BLOCK_PARCEL_LAYER_LIMIT = 5000


class BlockParcelLayerProjectNotFoundError(LookupError):
    """Raised when block/parcel runs are requested for an unknown project."""

    def __init__(self, project_id: uuid.UUID) -> None:
        self.project_id = project_id
        super().__init__(f"project {project_id} was not found")


@dataclass(frozen=True, slots=True)
class BlockParcelRunSummary:
    id: uuid.UUID
    project_id: uuid.UUID
    status: str
    mode: str
    seed: int
    working_srid: int
    generated_block_count: int
    generated_parcel_count: int
    created_at: datetime
    finished_at: datetime | None


class BlockParcelLayerQueryRepository(Protocol):
    """Read-only persistence port for generated block/parcel map reads."""

    def project_exists(self, *, project_id: uuid.UUID) -> bool:
        ...

    def list_runs(self, *, project_id: uuid.UUID) -> list[BlockParcelRunSummary]:
        ...

class BlockParcelLayerQueryService:
    """Validate block/parcel map reads and keep spatial SQL behind a repository port."""

    def __init__(self, repository: BlockParcelLayerQueryRepository) -> None:
        self._repository = repository

    def list_runs(
        self,
        *,
        project_id: uuid.UUID,
    ) -> tuple[BlockParcelRunSummary, ...]:
        if not self._repository.project_exists(project_id=project_id):
            raise BlockParcelLayerProjectNotFoundError(project_id)
        return tuple(self._repository.list_runs(project_id=project_id))
