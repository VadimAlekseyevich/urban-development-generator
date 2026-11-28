from functools import lru_cache

from backend.app.adapters.local_artifact_store import LocalArtifactStore
from backend.app.core.config import settings


@lru_cache(maxsize=1)
def get_runtime_artifact_store() -> LocalArtifactStore:
    return LocalArtifactStore(settings.storage_root)
