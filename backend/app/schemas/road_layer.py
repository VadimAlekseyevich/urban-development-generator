import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class RoadRunSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    status: str
    mode: str
    seed: int
    working_srid: int = Field(gt=0)
    generated_road_count: int = Field(ge=0)
    created_at: datetime
    finished_at: datetime | None


class RoadGraphDiagnosticsResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: uuid.UUID
    edge_count: int = Field(ge=0)
    road_count: int = Field(ge=0)
    node_count: int = Field(ge=0)
    component_count: int = Field(ge=0)
    dead_end_node_count: int = Field(ge=0)
    dead_end_ratio: float = Field(ge=0.0, le=1.0)
    total_length_m: float = Field(ge=0.0)
    class_counts: dict[str, int]
    origin_counts: dict[str, int]
