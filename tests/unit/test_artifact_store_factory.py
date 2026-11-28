from pathlib import Path

import pytest

from backend.app.adapters.artifact_store_factory import build_artifact_store
from backend.app.adapters.local_artifact_store import LocalArtifactStore
from backend.app.core.config import Settings


def test_artifact_store_factory_defaults_to_local(tmp_path: Path) -> None:
    config = Settings(_env_file=None, storage_root=tmp_path)
    assert isinstance(build_artifact_store(config), LocalArtifactStore)


def test_removed_s3_backend_is_rejected() -> None:
    with pytest.raises(ValueError, match="artifact_store_backend"):
        Settings(_env_file=None, artifact_store_backend="s3")
