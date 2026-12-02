import uuid

from fastapi import APIRouter, HTTPException

from backend.app.api.dependencies import ZoningLayerQueryServiceDep
from backend.app.application.zoning_layers import (
    ZoningProjectNotFoundError,
    ZoningRunSummary,
)
from backend.app.schemas.zoning_layer import (
    ZoningRunSummaryResponse,
)

router = APIRouter(tags=["zoning"])


@router.get(
    "/projects/{project_id}/zoning-runs",
    response_model=list[ZoningRunSummaryResponse],
)
def list_zoning_runs(
    project_id: uuid.UUID,
    service: ZoningLayerQueryServiceDep,
) -> tuple[ZoningRunSummary, ...]:
    try:
        return service.list_runs(project_id=project_id)
    except ZoningProjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc
