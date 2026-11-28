import pytest

from core.urban_generator.domain import (
    StageContractError,
    StageFingerprint,
    StageResult,
    build_stage_fingerprint,
    require_stage_input,
    validate_stage_metadata,
)


def test_stage_input_validation_rejects_wrong_type() -> None:
    assert require_stage_input(7, int, stage_name="roads") == 7
    with pytest.raises(StageContractError, match="roads input must be int"):
        require_stage_input("not-an-int", int, stage_name="roads")


def test_stage_metadata_rejects_self_and_duplicate_dependencies() -> None:
    with pytest.raises(StageContractError, match="cannot depend on itself"):
        validate_stage_metadata("roads", "1.0.0", ("roads",))

    with pytest.raises(StageContractError, match="duplicate stage dependency"):
        validate_stage_metadata("roads", "1.0.0", ("zoning", "zoning"))


def test_fingerprint_builder_is_order_sensitive_and_validated() -> None:
    first = build_stage_fingerprint("roads", b"input")
    assert first == build_stage_fingerprint("roads", b"input")
    assert first != build_stage_fingerprint(b"input", "roads")
    assert len(first.value) == len("sha256:") + 64

    with pytest.raises(StageContractError, match="fingerprint must use sha256"):
        StageFingerprint(value="not-a-fingerprint")


def test_stage_result_requires_immutable_structured_diagnostics() -> None:
    fingerprint = build_stage_fingerprint("roads")
    with pytest.raises(StageContractError, match="immutable tuple"):
        StageResult(output=1, fingerprint=fingerprint, diagnostics=[])
