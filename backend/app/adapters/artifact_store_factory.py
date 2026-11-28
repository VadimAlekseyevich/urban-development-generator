from functools import lru_cache

from backend.app.adapters.local_artifact_store import LocalArtifactStore
from backend.app.core.config import Settings, settings

ArtifactStoreAdapter = LocalArtifactStore


def build_artifact_store(config: Settings) -> LocalArtifactStore:
    return LocalArtifactStore(config.storage_root)


@lru_cache(maxsize=1)
def get_runtime_artifact_store() -> LocalArtifactStore:
    return build_artifact_store(settings)
