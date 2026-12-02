import uuid

from fastapi import APIRouter, HTTPException

from backend.app.api.dependencies import SourceLayerQueryServiceDep
from backend.app.application.source_layers import (
    ProjectBoundaryFeature,
    SourceLayerProjectNotFoundError,
)
from backend.app.schemas.source_layer import (
    ProjectBoundaryGeoJSONResponse,
)

router = APIRouter(tags=["source-layers"])


@router.get(
    "/projects/{project_id}/boundary/geojson",
    response_model=ProjectBoundaryGeoJSONResponse,
)
def get_project_boundary_geojson(
    project_id: uuid.UUID,
    service: SourceLayerQueryServiceDep,
) -> ProjectBoundaryFeature:
    try:
        return service.get_project_boundary(project_id=project_id)
    except SourceLayerProjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc
