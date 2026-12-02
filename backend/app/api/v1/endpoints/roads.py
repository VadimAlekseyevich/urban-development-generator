import uuid

from fastapi import APIRouter, HTTPException, status

from backend.app.api.dependencies import RoadLayerQueryServiceDep
from backend.app.application.road_layers import (
    RoadLayerProjectNotFoundError,
    RoadLayerRunNotFoundError,
)
from backend.app.schemas.road_layer import (
    RoadGraphDiagnosticsResponse,
    RoadRunSummaryResponse,
)

router = APIRouter(tags=["roads"])


@router.get(
    "/projects/{project_id}/road-runs",
    response_model=list[RoadRunSummaryResponse],
)
def list_road_runs(
    project_id: uuid.UUID,
    service: RoadLayerQueryServiceDep,
) -> list[RoadRunSummaryResponse]:
    try:
        runs = service.list_runs(project_id=project_id)
    except RoadLayerProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [RoadRunSummaryResponse.model_validate(run) for run in runs]


@router.get(
    "/projects/{project_id}/road-runs/{run_id}/diagnostics",
    response_model=RoadGraphDiagnosticsResponse,
)
def get_road_graph_diagnostics(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    service: RoadLayerQueryServiceDep,
) -> RoadGraphDiagnosticsResponse:
    try:
        result = service.get_diagnostics(project_id=project_id, run_id=run_id)
    except RoadLayerRunNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return RoadGraphDiagnosticsResponse.model_validate(result)
