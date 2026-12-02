import uuid

from fastapi import APIRouter, HTTPException, status

from backend.app.api.dependencies import BuildingLayerQueryServiceDep
from backend.app.application.building_layers import (
    BuildingLayerProjectNotFoundError,
)
from backend.app.schemas.building_layer import (
    BuildingRunSummaryResponse,
)

router = APIRouter(tags=["buildings"])


@router.get(
    "/projects/{project_id}/building-runs",
    response_model=list[BuildingRunSummaryResponse],
)
def list_building_runs(
    project_id: uuid.UUID,
    service: BuildingLayerQueryServiceDep,
) -> list[BuildingRunSummaryResponse]:
    try:
        runs = service.list_runs(project_id=project_id)
    except BuildingLayerProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return [BuildingRunSummaryResponse.model_validate(run) for run in runs]
