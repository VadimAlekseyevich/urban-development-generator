import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ExportArtifactRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    artifact_id: uuid.UUID
    filename: str
    size_bytes: int = Field(ge=0)
    checksum: str
    content_type: str


class ExportJobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_id: uuid.UUID
    project_id: uuid.UUID
    status: str
    attempt_count: int = Field(ge=0)
    max_attempts: int = Field(gt=0)
    dataset_version_id: uuid.UUID | None
    run_id: uuid.UUID | None
    bbox: tuple[float, float, float, float]
    artifact: ExportArtifactRead | None
    error_class: str | None
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
