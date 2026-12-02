from collections.abc import Iterator
from typing import BinaryIO

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from core.urban_generator.domain import ArtifactRef, ArtifactStore


def export_download(
    store: ArtifactStore, artifact: tuple[ArtifactRef, str, int], *, content_type: str,
) -> StreamingResponse:
    ref, filename, size_bytes = artifact
    try:
        source = store.open(ref)
    except KeyError as exc:
        raise HTTPException(status_code=409, detail="export artifact bytes are missing") from exc
    return StreamingResponse(
        _read_chunks(source),
        media_type=content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(size_bytes),
        },
    )


def _read_chunks(source: BinaryIO) -> Iterator[bytes]:
    with source:
        while chunk := source.read(1024 * 1024):
            yield chunk
