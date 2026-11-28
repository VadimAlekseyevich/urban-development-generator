import json
from pathlib import Path

import httpx
import pytest
from shapely.geometry import box, mapping

from scripts.import_demo_bundle import import_bundle, inspect_bundle, sha256, wait_ready


def _bundle(path: Path) -> None:
    path.joinpath("boundary.geojson").write_text(json.dumps(mapping(box(39, 54, 39.01, 54.01))))
    for name in ("roads", "buildings", "landuse"):
        path.joinpath(name + ".geojson").write_text(json.dumps({
            "type": "FeatureCollection",
            "features": [{"type": "Feature", "properties": {}, "geometry": mapping(
                box(39, 54, 39.001, 54.001)
            )}],
        }))


def test_missing_dem_fails_before_http(tmp_path: Path) -> None:
    _bundle(tmp_path)
    with pytest.raises(ValueError, match="dem"):
        inspect_bundle(tmp_path)


def test_bundle_import_uses_real_endpoint_contract_and_checksums(tmp_path: Path) -> None:
    _bundle(tmp_path)
    requests = []
    artifacts = iter(("roads", "buildings", "landuse"))

    def handle(request: httpx.Request) -> httpx.Response:
        route = request.url.path
        requests.append((request.method, route))
        if route.endswith("/projects"):
            return httpx.Response(201, json={"id": "project"})
        if route.endswith("/boundary"):
            assert json.loads(request.content)["source_srid"] == 4326
            return httpx.Response(200, json={})
        if route.endswith("/uploads"):
            kind = next(artifacts)
            return httpx.Response(201, json={
                "artifact_id": kind, "checksum": "sha256:" + sha256(
                    tmp_path / (kind + ".geojson")
                ),
            })
        if route.endswith("/ingests"):
            payload = json.loads(request.content)
            assert payload["artifact_id"] == payload["dataset_kind"]
            assert payload["source_format"] == "geojson"
            return httpx.Response(201, json={
                "dataset_version_id": payload["artifact_id"], "job_id": "job",
            })
        return httpx.Response(200, json={"status": "ready"})

    result = tmp_path / "result.json"
    with httpx.Client(
        base_url="http://localhost/api/v1/", transport=httpx.MockTransport(handle),
    ) as client:
        record = import_bundle(client, tmp_path, result, name="Test", without_dem=True)
        assert record["status"] == "ready"
        assert record["dataset_version_ids"] == ["roads", "buildings", "landuse"]
        assert json.loads(result.read_text()) == record
        assert len(requests) == 11
        with pytest.raises(FileExistsError):
            import_bundle(client, tmp_path, result, name="Duplicate", without_dem=True)
        assert len(requests) == 11


def test_worker_failure_is_not_ready() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "status": "failed", "retry_pending": False, "error_code": "invalid",
        })

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(RuntimeError, match="invalid"):
            wait_ready(client, "http://localhost/ingest", 1)
