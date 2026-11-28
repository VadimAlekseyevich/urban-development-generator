"""Prepare real OSM/DEM demo files without creating database records."""

from __future__ import annotations

import argparse
import json
import math
import tempfile
from collections.abc import Iterable
from pathlib import Path
from types import MappingProxyType
from typing import Any

import httpx
import numpy as np
import pyogrio
import rasterio
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds
from shapely import make_valid
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Point, Polygon, box, mapping
from shapely.geometry.base import BaseGeometry

from backend.app.services.osm_mapping import MappedOsmFeature, OsmTagMapper
from backend.app.services.osm_pbf_reader import (
    OsmElementType,
    OsmFeature,
    OsmFeatureBatch,
    OsmFeatureCategory,
)
from backend.app.services.osm_road_semantics import OsmRoadSemanticsNormalizer
from backend.app.services.ryazan_bounds import DEFAULT_BBOX, RYAZAN_BBOX, validate_bbox
from scripts.import_demo_bundle import inspect_bundle, sha256

GEOFABRIK_URL = (
    "https://download.geofabrik.de/russia/"
    "central-fed-district-latest.osm.pbf"
)
TAG_COLUMNS = (
    "access",
    "aeroway",
    "amenity",
    "barrier",
    "bridge",
    "building",
    "building:levels",
    "building:part",
    "capacity",
    "craft",
    "emergency",
    "healthcare",
    "height",
    "highway",
    "historic",
    "junction",
    "landuse",
    "lanes",
    "layer",
    "leisure",
    "man_made",
    "maxspeed",
    "military",
    "name",
    "natural",
    "office",
    "oneway",
    "operator",
    "place",
    "public_transport",
    "railway",
    "ref",
    "service",
    "shop",
    "sport",
    "surface",
    "tourism",
    "tunnel",
    "type",
    "water",
    "waterway",
    "wetland",
    "width",
)

DEM_TILE = "Copernicus_DSM_COG_10_N54_00_E039_00_DEM"
DEM_URL = f"https://copernicus-dem-30m.s3.amazonaws.com/{DEM_TILE}/{DEM_TILE}.tif"
MAX_DOWNLOAD_BYTES = 2 * 1024**3
SPECS = (
    ("roads.geojson", "lines", OsmFeatureCategory.ROADS),
    ("buildings.geojson", "multipolygons", OsmFeatureCategory.BUILDINGS),
    ("landuse.geojson", "multipolygons", OsmFeatureCategory.LANDUSE),
    ("water_lines.geojson", "lines", OsmFeatureCategory.WATER),
    ("water_polygons.geojson", "multipolygons", OsmFeatureCategory.WATER),
    ("facilities.geojson", "points", OsmFeatureCategory.POI),
)


def download(url: str, path: Path) -> None:
    if path.is_file() and path.stat().st_size > 0:
        print(f"Using cached input: {path}", flush=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    print(f"Downloading {url}", flush=True)
    try:
        with (
            httpx.stream("GET", url, follow_redirects=True, timeout=120) as response,
            temporary.open("wb") as output,
        ):
            response.raise_for_status()
            count = 0
            reported = 0
            total = response.headers.get("content-length")
            expected = int(total) if total and total.isdecimal() else None
            # Content-Length describes encoded bytes. iter_bytes decodes them.
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                expected = None
            if expected is not None and expected > MAX_DOWNLOAD_BYTES:
                raise ValueError("Download exceeds 2 GiB limit")
            for chunk in response.iter_bytes(chunk_size=1024**2):
                count += len(chunk)
                if count > MAX_DOWNLOAD_BYTES:
                    raise ValueError("Download exceeds 2 GiB limit")
                output.write(chunk)
                if count - reported >= 16 * 1024**2:
                    reported = count
                    progress = f"{count / 1024**2:.1f} MiB"
                    if expected:
                        progress += f" / {expected / 1024**2:.1f} MiB"
                    print(f"Downloading {path.name}: {progress}", flush=True)
            if count == 0 or (expected is not None and count != expected):
                raise ValueError("Empty or incomplete download")
        temporary.replace(path)
        print(f"Downloaded {path.name}: {count / 1024**2:.1f} MiB", flush=True)
    finally:
        temporary.unlink(missing_ok=True)


def _json_tags(value: object) -> dict[str, str]:
    if value is None or not isinstance(value, str) or not value.strip():
        return {}
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return {}
    if not isinstance(decoded, dict):
        return {}
    return {
        str(key): str(item)
        for key, item in decoded.items()
        if item is not None and str(item).strip()
    }


def _tags_from_row(row: dict[str, object]) -> dict[str, str]:
    tags = _json_tags(row.get("other_tags"))
    for key in TAG_COLUMNS:
        value = row.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text and text.lower() != "nan":
            tags[key] = text
    return dict(sorted(tags.items()))


def _polygonal(geometry: BaseGeometry) -> BaseGeometry | None:
    candidate = geometry if geometry.is_valid else make_valid(geometry)
    if candidate.is_empty:
        return None
    if isinstance(candidate, (Polygon, MultiPolygon)):
        return candidate
    if candidate.geom_type == "GeometryCollection":
        polygons: list[Polygon] = []
        for part in candidate.geoms:
            if isinstance(part, Polygon):
                polygons.append(part)
            elif isinstance(part, MultiPolygon):
                polygons.extend(part.geoms)
        if polygons:
            return MultiPolygon(polygons)
    return None


def _linear(geometry: BaseGeometry) -> BaseGeometry | None:
    candidate = geometry if geometry.is_valid else make_valid(geometry)
    if candidate.is_empty:
        return None
    if isinstance(candidate, (LineString, MultiLineString)):
        return candidate
    return None


def _osm_id(row: dict[str, object], *, fallback: int) -> int:
    for key in ("osm_id", "osm_way_id"):
        value = row.get(key)
        if value is None:
            continue
        try:
            return abs(int(str(value)))
        except ValueError:
            continue
    return fallback


def _read_osm_layer(
    source: Path, *, layer: str,
    bbox: tuple[float, float, float, float] = RYAZAN_BBOX,
) -> list[dict[str, object]]:
    print(f"Reading OSM layer {layer!r} inside Ryazan bbox...")
    frame = pyogrio.read_dataframe(
        source,
        layer=layer,
        bbox=bbox,
        use_arrow=False,
        TAGS_FORMAT="JSON",
    )
    geometry_column = frame.geometry.name
    rows: list[dict[str, object]] = []
    for values in frame.itertuples(index=False, name=None):
        row = dict(zip((str(column) for column in frame.columns), values, strict=True))
        row["geometry"] = row.pop(geometry_column)
        rows.append(row)
    print(f"  read {len(rows)} raw features")
    return rows


def _feature_batch(
    rows: Iterable[dict[str, object]],
    *,
    category: OsmFeatureCategory,
    source_layer: str,
) -> OsmFeatureBatch:
    features: list[OsmFeature] = []
    seen: set[str] = set()

    for position, row in enumerate(rows):
        geometry = row.get("geometry")
        if not isinstance(geometry, BaseGeometry) or geometry.is_empty:
            continue

        tags = _tags_from_row(row)
        if category is OsmFeatureCategory.ROADS:
            if not tags.get("highway"):
                continue
            geometry = _linear(geometry)
            element_type = OsmElementType.WAY
        elif category is OsmFeatureCategory.BUILDINGS:
            if not (tags.get("building") or tags.get("building:part")):
                continue
            geometry = _polygonal(geometry)
            element_type = OsmElementType.RELATION
        elif category is OsmFeatureCategory.POI:
            if not isinstance(geometry, Point) or not any(
                tags.get(key) for key in (
                    "amenity", "healthcare", "shop", "tourism", "leisure",
                    "office", "craft", "public_transport", "emergency",
                )
            ):
                continue
            element_type = OsmElementType.NODE
        elif category is OsmFeatureCategory.LANDUSE:
            if not tags.get("landuse"):
                continue
            geometry = _polygonal(geometry)
            element_type = OsmElementType.RELATION
        elif category is OsmFeatureCategory.WATER:
            is_water = bool(
                tags.get("waterway")
                or tags.get("water")
                or tags.get("wetland")
                or tags.get("natural")
                in {"water", "wetland", "bay", "strait", "coastline"}
                or tags.get("landuse") in {"reservoir", "basin"}
            )
            if not is_water:
                continue
            if source_layer == "lines":
                geometry = _linear(geometry)
                element_type = OsmElementType.WAY
            else:
                geometry = _polygonal(geometry)
                element_type = OsmElementType.RELATION
        else:
            continue

        if geometry is None or geometry.is_empty or not geometry.is_valid:
            continue

        osm_id = _osm_id(row, fallback=position + 1)
        source_feature_id = f"osm:{source_layer}:{category.value}:{osm_id}:{position}"
        if source_feature_id in seen:
            continue
        seen.add(source_feature_id)
        features.append(
            OsmFeature(
                source_feature_id=source_feature_id,
                element_type=element_type,
                osm_id=osm_id,
                tags=MappingProxyType(tags),
                geometry=geometry,
            )
        )

    return OsmFeatureBatch(
        category=category,
        source_layer=source_layer,
        start_feature=0,
        features=tuple(features),
        crs="EPSG:4326",
    )


def feature_json(feature: MappedOsmFeature) -> dict[str, Any]:
    properties = dict(feature.canonical_attributes)
    # GDAL GeoJSON may convert nested properties to strings. Keep typed
    # canonical columns flat and retain raw tags as explicit JSON text.
    properties.pop("attributes_json", None)
    properties["osm_tags_json"] = json.dumps(
        dict(feature.source_tags), ensure_ascii=False, sort_keys=True,
    )
    properties["osm_mapping_version"] = feature.mapping_version
    properties["source_feature_id"] = feature.source_feature_id
    if feature.target_layer.value == "roads":
        semantics = OsmRoadSemanticsNormalizer().normalize(feature.source_tags)
        properties.update({
            "one_way": semantics.one_way,
            "one_way_direction": semantics.one_way_direction.value,
            "bridge": semantics.bridge,
            "tunnel": semantics.tunnel,
            "layer": semantics.layer,
        })
    return {
        "type": "Feature", "geometry": mapping(feature.geometry),
        "properties": properties,
    }


def write_json(path: Path, data: object) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8",
    )


def crop_dem(
    source: Path, destination: Path, bounds: tuple[float, float, float, float],
) -> None:
    # Include a margin for slope calculations near the project boundary.
    west, south, east, north = bounds
    buffered = (west - 0.002, south - 0.002, east + 0.002, north + 0.002)
    with rasterio.open(source) as raster:
        if raster.crs is None or raster.count != 1:
            raise ValueError("DEM must be a georeferenced single-band raster")
        if not raster.transform.is_rectilinear or raster.transform.e >= 0:
            raise ValueError("DEM must use a north-up raster grid")
        left, bottom, right, top = transform_bounds("EPSG:4326", raster.crs, *buffered)
        extent = raster.bounds
        if not (extent.left <= left and extent.bottom <= bottom
                and extent.right >= right and extent.top >= top):
            raise ValueError("DEM does not cover project and slope margin")
        raw = from_bounds(left, bottom, right, top, raster.transform)
        col = max(0, math.floor(raw.col_off))
        row = max(0, math.floor(raw.row_off))
        end_col = min(raster.width, math.ceil(raw.col_off + raw.width))
        end_row = min(raster.height, math.ceil(raw.row_off + raw.height))
        window = Window(col, row, end_col - col, end_row - row)
        if window.width * window.height > 10_000_000:
            raise ValueError("DEM crop exceeds 10 million cells")
        data = raster.read(1, window=window, masked=True)
        if np.ma.getmaskarray(data).any() or not np.isfinite(data.data).all():
            raise ValueError("DEM crop has missing/nonfinite elevation pixels")
        profile = {
            "driver": "GTiff", "dtype": raster.dtypes[0], "count": 1,
            "width": data.shape[1], "height": data.shape[0],
            "crs": raster.crs, "transform": raster.window_transform(window),
            "compress": "deflate", "nodata": raster.nodata,
        }
        with rasterio.open(destination, "w", **profile) as output:
            output.write(data.data, 1)


def prepare(
    pbf: Path, dem: Path, destination: Path,
    bounds: tuple[float, float, float, float], *, pbf_origin: str, dem_origin: str,
) -> None:
    validate_bbox(bounds)
    if destination.exists():
        raise FileExistsError(f"Destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    west, south, east, north = bounds
    context = (west - 0.002, south - 0.002, east + 0.002, north + 0.002)
    coverage = box(*context)
    mapper = OsmTagMapper()
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        staged = Path(temp) / "bundle"
        staged.mkdir()
        write_json(staged / "boundary.geojson", mapping(box(*bounds)))
        rows = {
            layer: _read_osm_layer(pbf, layer=layer, bbox=context)
            for layer in ("lines", "multipolygons", "points")
        }
        counts = {}
        for filename, layer, category in SPECS:
            batch = _feature_batch(rows[layer], category=category, source_layer=layer)
            mapped = mapper.map_batch(batch)
            features = [
                feature_json(feature) for feature in mapped.features
                if coverage.intersects(feature.geometry)
            ]
            counts[filename] = len(features)
            if features:
                write_json(staged / filename, {
                    "type": "FeatureCollection", "features": features,
                })
            print(f"{filename}: {len(features)} objects", flush=True)
        crop_dem(dem, staged / "dem.tif", bounds)
        _, entries, warnings = inspect_bundle(staged)
        write_json(staged / "sources.json", {
            "working_srid": 32637, "bbox": list(bounds), "context_bbox": list(context),
            "pbf": {"origin": pbf_origin, "sha256": sha256(pbf), "name": pbf.name},
            "dem": {"origin": dem_origin, "sha256": sha256(dem), "name": dem.name},
            "osm_attribution": "© OpenStreetMap contributors, ODbL",
            "dem_attribution": (
                "Copernicus DEM GLO-30 if default source; see provider licence. "
                "Custom DEM: record its provider and licence separately."
            ),
            "mapping_version": mapper.ruleset_version, "counts": counts,
            "boundary_sha256": sha256(staged / "boundary.geojson"),
            "files": entries, "warnings": warnings + [
                "OSM coverage is not guaranteed; absent data is not proof of free land.",
                "No authoritative legal constraint layer is produced.",
                "Facilities include mapped point POIs only.",
                "Default DEM is a surface model, not bare-earth terrain.",
            ],
        })
        staged.rename(destination)
    print(f"Prepared bundle: {destination}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--pbf", type=Path)
    parser.add_argument("--dem", type=Path)
    parser.add_argument("--bbox", nargs=4, type=float, default=DEFAULT_BBOX)
    args = parser.parse_args()
    bounds = tuple(args.bbox)
    validate_bbox(bounds)
    if args.output.exists():
        raise FileExistsError(f"Destination already exists: {args.output}")
    pbf = args.pbf or args.cache / "central-fed-district-latest.osm.pbf"
    dem = args.dem or args.cache / (DEM_TILE + ".tif")
    if args.pbf is None:
        download(GEOFABRIK_URL, pbf)
    if args.dem is None:
        download(DEM_URL, dem)
    prepare(
        pbf, dem, args.output, bounds,
        pbf_origin=GEOFABRIK_URL if args.pbf is None else "user-supplied local PBF",
        dem_origin=DEM_URL if args.dem is None else "user-supplied local DEM",
    )


if __name__ == "__main__":
    main()
