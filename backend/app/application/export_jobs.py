"""Job lifecycle shared by the GeoJSON and GeoPackage writers."""

import hashlib
import json
import math
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from core.urban_generator.domain.errors import TransientError, UrbanGeneratorError


def normalize_export_bbox(
    bbox: tuple[float, float, float, float], error: type[ValueError],
) -> tuple[float, float, float, float]:
    if not isinstance(bbox, tuple) or len(bbox) != 4:
        raise error("bbox must contain west,south,east,north")
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        for value in bbox
    ):
        raise error("bbox coordinates must be finite numbers")
    west, south, east, north = (float(value) for value in bbox)
    if not -180 <= west < east <= 180 or not -90 <= south < north <= 90:
        raise error("bbox must be a valid non-wrapping EPSG:4326 extent")
    return west, south, east, north


def export_idempotency_key(format_name: str, payload: dict[str, object]) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")
    return format_name + ":" + hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class ExportArtifactSnapshot:
    artifact_id: uuid.UUID
    filename: str
    size_bytes: int
    checksum: str
    content_type: str


class ExportClaimDisposition(StrEnum):
    STARTED = "started"
    ALREADY_SUCCEEDED = "already_succeeded"
    IN_PROGRESS = "in_progress"
    EXHAUSTED = "exhausted"


@dataclass(frozen=True, slots=True)
class ExportJobContext[Spec]:
    job_id: uuid.UUID
    project_id: uuid.UUID
    spec: Spec
    attempt_count: int
    max_attempts: int


@dataclass(frozen=True, slots=True)
class ExportClaim[Spec]:
    disposition: ExportClaimDisposition
    attempt_count: int
    max_attempts: int
    context: ExportJobContext[Spec] | None = None


class ExportExecutionRepository[Spec, Output](Protocol):
    def claim(self, *, job_id: uuid.UUID) -> ExportClaim[Spec]: ...
    def complete(self, *, context: ExportJobContext[Spec], result: Output) -> None: ...
    def fail(self, *, context: ExportJobContext[Spec], error: UrbanGeneratorError) -> bool: ...


class ExportPipeline[Spec, Output](Protocol):
    def execute(self, context: ExportJobContext[Spec]) -> Output: ...


class ExportRunStatus(StrEnum):
    SUCCEEDED = "succeeded"
    ALREADY_SUCCEEDED = "already_succeeded"
    IN_PROGRESS = "in_progress"
    EXHAUSTED = "exhausted"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ExportRunResult[Output]:
    job_id: uuid.UUID
    status: ExportRunStatus
    attempt_count: int
    max_attempts: int
    retryable: bool = False
    output: Output | None = None


class ExportJobService[Spec, Output]:
    def __init__(
        self, *, format_name: str, repository: ExportExecutionRepository[Spec, Output],
        pipeline: ExportPipeline[Spec, Output],
    ) -> None:
        self._format_name = format_name
        self._repository = repository
        self._pipeline = pipeline

    def run(self, *, job_id: uuid.UUID) -> ExportRunResult[Output]:
        claim = self._repository.claim(job_id=job_id)
        if claim.disposition is not ExportClaimDisposition.STARTED:
            return ExportRunResult(
                job_id, ExportRunStatus(claim.disposition.value),
                claim.attempt_count, claim.max_attempts,
            )
        context = claim.context
        if context is None:
            raise RuntimeError("started export claim must include context")
        try:
            output = self._pipeline.execute(context)
            self._repository.complete(context=context, result=output)
        except UrbanGeneratorError as error:
            return self._failed(context, error)
        except Exception as exc:
            return self._failed(context, TransientError(
                f"{self._format_name} export failed unexpectedly",
                details={"exception_type": type(exc).__name__},
            ))
        return ExportRunResult(
            job_id, ExportRunStatus.SUCCEEDED, context.attempt_count, context.max_attempts,
            output=output,
        )

    def _failed(
        self, context: ExportJobContext[Spec], error: UrbanGeneratorError,
    ) -> ExportRunResult[Output]:
        retryable = self._repository.fail(context=context, error=error)
        return ExportRunResult(
            context.job_id, ExportRunStatus.FAILED, context.attempt_count, context.max_attempts,
            retryable=retryable,
        )
