import uuid

from fastapi import APIRouter, HTTPException, status

from backend.app.api.dependencies import InfrastructureLayerQueryServiceDep
from backend.app.application.infrastructure_layers import (
    InfrastructureLayerProjectNotFoundError,
    InfrastructureLayerRunNotFoundError,
    InfrastructureReadModelNotReadyError,
)
from backend.app.schemas.infrastructure_layer import (
    InfrastructureMetricsResponse,
    InfrastructureRunSummaryResponse,
)

router = APIRouter(tags=["infrastructure"])


@router.get(
    "/projects/{project_id}/infrastructure-runs",
    response_model=list[InfrastructureRunSummaryResponse],
)
def list_infrastructure_runs(
    project_id: uuid.UUID,
    service: InfrastructureLayerQueryServiceDep,
) -> list[InfrastructureRunSummaryResponse]:
    try:
        runs = service.list_runs(project_id=project_id)
    except InfrastructureLayerProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return [
        InfrastructureRunSummaryResponse.model_validate(run)
        for run in runs
    ]


@router.get(
    "/projects/{project_id}/infrastructure-runs/{run_id}/metrics",
    response_model=InfrastructureMetricsResponse,
)
def get_infrastructure_metrics(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    service: InfrastructureLayerQueryServiceDep,
) -> InfrastructureMetricsResponse:
    try:
        result = service.get_metrics(
            project_id=project_id,
            run_id=run_id,
        )
    except InfrastructureLayerRunNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except InfrastructureReadModelNotReadyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return InfrastructureMetricsResponse.model_validate(result)
