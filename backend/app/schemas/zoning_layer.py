import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ZoningRunSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    status: str
    mode: str
    seed: int
    working_srid: int = Field(gt=0)
    zone_count: int = Field(ge=0)
    created_at: datetime
    finished_at: datetime | None
