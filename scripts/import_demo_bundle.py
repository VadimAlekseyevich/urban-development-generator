"""Import a local demo bundle through the normal HTTP/ingest worker path."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path
from typing import Any

import httpx
import rasterio
from rasterio.warp import transform_bounds
from shapely.geometry import shape

LAYERS = (
    ("roads.geojson", "roads"),
    ("buildings.geojson", "buildings"),
    ("landuse.geojson", "landuse"),
    ("water.geojson", "water"),
    ("water_lines.geojson", "water"),
    ("water_polygons.geojson", "water"),
    ("facilities.geojson", "facilities"),
    ("constraints.geojson", "constraints"),
    ("dem.tif", "dem"),
)
MAX_UPLOAD = 1024**3


def read_boundary(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 2 * 1024**2:
        raise ValueError("Boundary exceeds 2 MiB")
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if "crs" in value:
        raise ValueError("Boundary must be RFC 7946 WGS84 without a CRS override")
    if value["type"] == "FeatureCollection":
        if len(value["features"]) != 1:
            raise ValueError("Boundary must contain exactly one feature")
        value = value["features"][0]
    if value["type"] == "Feature":
        if "crs" in value:
            raise ValueError("Boundary Feature must not override CRS")
        value = value["geometry"]
    if "crs" in value or value["type"] not in ("Polygon", "MultiPolygon"):
        raise ValueError("Boundary must be a WGS84 Polygon or MultiPolygon")
    geometry = shape(value)
    if geometry.is_empty or not geometry.is_valid or geometry.has_z or geometry.area <= 0:
        raise ValueError("Boundary must be a valid nonempty 2D polygon")
    west, south, east, north = geometry.bounds
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError("Boundary coordinates are outside WGS84")
    return value


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def inspect_bundle(
    directory: Path, *, without_dem: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    boundary = read_boundary(directory / "boundary.geojson")
    entries: list[dict[str, Any]] = []
    warnings = []
    for filename, kind in LAYERS:
        path = directory / filename
        if not path.is_file():
            warnings.append(f"Not supplied: {filename}")
            continue
        if path.stat().st_size <= 0 or path.stat().st_size > MAX_UPLOAD:
            raise ValueError(f"Invalid upload size: {filename}")
        if kind == "dem":
            with rasterio.open(path) as raster:
                if raster.crs is None or raster.count != 1:
                    raise ValueError("DEM must be a single-band georeferenced GeoTIFF")
                west, south, east, north = transform_bounds(
                    "EPSG:4326", raster.crs, *shape(boundary).bounds,
                )
                b = raster.bounds
                if not (b.left <= west and b.bottom <= south
                        and b.right >= east and b.top >= north):
                    raise ValueError("DEM extent does not cover the project boundary")
        else:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
            if value.get("type") != "FeatureCollection":
                raise ValueError(f"Expected a GeoJSON FeatureCollection: {filename}")
            if not isinstance(value.get("features"), list):
                raise ValueError(f"Missing features array: {filename}")
            if not value["features"]:
                warnings.append(f"No features in {filename}; not imported")
                continue
        entries.append({
            "filename": filename, "kind": kind,
            "format": "geotiff" if kind == "dem" else "geojson",
            "sha256": sha256(path),
        })
    kinds = {entry["kind"] for entry in entries}
    required = {"roads", "buildings", "landuse" if without_dem else "dem"}
    if missing := required - kinds:
        raise ValueError("Missing nonempty required layers: " + ", ".join(sorted(missing)))
    if {"water.geojson", "water_lines.geojson", "water_polygons.geojson"} <= {
        item["filename"] for item in entries
    } or (
        any(item["filename"] == "water.geojson" for item in entries)
        and any(item["filename"].startswith("water_") for item in entries)
    ):
        raise ValueError("Use water.geojson OR separate water_lines/water_polygons files")
    if without_dem and "dem" not in kinds:
        warnings.append("No DEM: choose landuse suitability; slopes cannot be evaluated")
    return boundary, entries, warnings


def checked(response: httpx.Response, expected: int) -> dict[str, Any]:
    if response.status_code != expected:
        raise RuntimeError(
            f"{response.request.method} {response.request.url}: "
            f"HTTP {response.status_code}: {response.text[:500]}"
        )
    return response.json()


def wait_ready(
    client: httpx.Client, url: str, timeout: float, *, interval: float = 1.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        state = checked(client.get(url), 200)
        if state["status"] == "ready":
            return state
        if state["status"] == "failed" and not state.get("retry_pending"):
            raise RuntimeError(
                f"Import failed: {state.get('error_code')} {state.get('error_message')}"
            )
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Import still not ready: {url}; last state: {state}")
        time.sleep(interval)


def import_bundle(
    client: httpx.Client, directory: Path, result_path: Path, *,
    name: str, working_srid: int = 32637, without_dem: bool = False,
    timeout: float = 180,
) -> dict[str, Any]:
    boundary, entries, warnings = inspect_bundle(directory, without_dem=without_dem)
    record: dict[str, Any] = {
        "status": "starting", "working_srid": working_srid,
        "boundary_sha256": sha256(directory / "boundary.geojson"),
        "warnings": warnings, "layers": entries,
    }
    # Reserve a new record before any remote mutation. Never silently duplicate
    # an earlier import on restart or overwrite its audit trail.
    with result_path.open("x", encoding="utf-8") as output:
        json.dump(record, output, ensure_ascii=False, indent=2)

    def save() -> None:
        temporary = result_path.with_suffix(result_path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        temporary.replace(result_path)

    try:
        project = checked(client.post("projects", json={
            "name": name, "working_srid": working_srid,
            "description": "Local demo bundle; source provenance is recorded alongside files.",
        }), 201)
        record["project_id"] = project["id"]
        record["status"] = "importing"
        save()
        root = f"projects/{project['id']}"
        checked(client.put(root + "/boundary", json={
            "source_srid": 4326, "geometry": boundary,
        }), 200)
        for entry in entries:
            path = directory / entry["filename"]
            if sha256(path) != entry["sha256"]:
                raise RuntimeError(f"Source changed after preflight: {path.name}")
            with path.open("rb") as source:
                mime = "image/tiff" if entry["kind"] == "dem" else "application/geo+json"
                artifact = checked(client.post(
                    "uploads", files={"file": (path.name, source, mime)},
                ), 201)
            entry["artifact_id"] = artifact["artifact_id"]
            save()
            if artifact["checksum"].removeprefix("sha256:") != entry["sha256"]:
                raise RuntimeError(f"Server checksum mismatch: {path.name}")
            state = checked(client.post(root + "/ingests", json={
                "artifact_id": artifact["artifact_id"],
                "dataset_kind": entry["kind"], "source_format": entry["format"],
            }), 201)
            entry["dataset_version_id"] = state["dataset_version_id"]
            entry["job_id"] = state["job_id"]
            save()
            state = wait_ready(
                client, root + "/ingests/" + state["dataset_version_id"], timeout,
            )
            entry["status"] = state["status"]
            save()
            print(f"{path.name}: ready", flush=True)
        record["status"] = "ready"
        record["dataset_version_ids"] = [entry["dataset_version_id"] for entry in entries]
        record["open"] = (
            f"http://localhost:5173/?project_id={project['id']}"
            f"&dataset_version_id={entries[0]['dataset_version_id']}"
        )
        save()
    except (Exception, KeyboardInterrupt) as exc:
        record["status"] = "incomplete"
        record["error"] = str(exc) or type(exc).__name__
        save()
        raise
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--api", default="http://localhost:8000/api/v1/")
    parser.add_argument("--name", default="Ryazan - real data")
    parser.add_argument("--working-srid", type=int, default=32637)
    parser.add_argument("--without-dem", action="store_true")
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--result", type=Path)
    args = parser.parse_args()
    result = args.result or args.directory / "import-result.json"
    with httpx.Client(base_url=args.api.rstrip("/") + "/", timeout=60) as client:
        record = import_bundle(
            client, args.directory, result, name=args.name,
            working_srid=args.working_srid, without_dem=args.without_dem,
            timeout=args.timeout,
        )
    for warning in record["warnings"]:
        print("Warning:", warning)
    print("Data imported, not generated. Open:", record["open"])


if __name__ == "__main__":
    main()
