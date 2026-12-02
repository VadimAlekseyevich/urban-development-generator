import uuid

from fastapi import APIRouter, HTTPException, status

from backend.app.api.dependencies import BlockParcelLayerQueryServiceDep
from backend.app.application.block_parcel_layers import (
    BlockParcelLayerProjectNotFoundError,
)
from backend.app.schemas.block_parcel_layer import (
    BlockParcelRunSummaryResponse,
)

router = APIRouter(tags=["blocks-parcels"])


@router.get(
    "/projects/{project_id}/block-runs",
    response_model=list[BlockParcelRunSummaryResponse],
)
def list_block_runs(
    project_id: uuid.UUID,
    service: BlockParcelLayerQueryServiceDep,
) -> list[BlockParcelRunSummaryResponse]:
    try:
        runs = service.list_runs(project_id=project_id)
    except BlockParcelLayerProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return [BlockParcelRunSummaryResponse.model_validate(run) for run in runs]
