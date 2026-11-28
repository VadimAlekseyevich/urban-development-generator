import pytest

from core.urban_generator.domain import (
    ArtifactContractError,
    ArtifactRef,
    ArtifactStat,
    ArtifactState,
)


@pytest.mark.parametrize(
    "key",
    [
        "/tmp/result.bin",
        "../result.bin",
        "runs/../result.bin",
        "runs//result.bin",
        "C:\\temp\\result.bin",
        "s3://bucket/result.bin",
    ],
)
def test_artifact_ref_rejects_filesystem_and_storage_path_leakage(key: str) -> None:
    with pytest.raises(ArtifactContractError):
        ArtifactRef(key=key)


def test_artifact_ref_allows_logical_namespaces() -> None:
    ref = ArtifactRef(key="projects/p-001/runs/r-001/suitability.tif")
    assert ref.key == "projects/p-001/runs/r-001/suitability.tif"
    assert ref.state is ArtifactState.TEMPORARY


def test_artifact_stat_validates_checksum_and_size() -> None:
    ref = ArtifactRef(key="runs/r-001/report.json")

    with pytest.raises(ArtifactContractError, match="checksum must use sha256"):
        ArtifactStat(ref=ref, size_bytes=1, checksum="md5:bad")

    with pytest.raises(ArtifactContractError, match="non-negative"):
        ArtifactStat(
            ref=ref,
            size_bytes=-1,
            checksum="sha256:" + "0" * 64,
        )
