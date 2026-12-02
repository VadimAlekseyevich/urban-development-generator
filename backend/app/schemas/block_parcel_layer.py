import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class BlockParcelRunSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    status: str
    mode: str
    seed: int
    working_srid: int = Field(gt=0)
    generated_block_count: int = Field(ge=0)
    generated_parcel_count: int = Field(ge=0)
    created_at: datetime
    finished_at: datetime | None
